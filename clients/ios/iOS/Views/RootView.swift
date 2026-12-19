import CoreSpotlight
import SwiftUI

/// Muse UI 语言 × 箱庭四格原生功能主壳：
/// 顶部统一悬浮玻璃栏（左 `=` 抽屉 + 正中虹夏活头像 Zoom 展开 3 格中控页 + 右情境操作）+ 底部四格纯黑白液态玻璃底栏（聊天 / 今天 / 工坊 / 邮箱）。
struct RootView: View {
    @EnvironmentObject var model: AppModel
    @Environment(HakoniwaModel.self) private var life
    @EnvironmentObject var recorder: PhoneRecorder
    @EnvironmentObject var watch: WatchReceiver
    @ObservedObject private var adhd = ADHDSessionStore.shared
    @Environment(\.colorScheme) private var systemScheme
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.scenePhase) private var scenePhase

    @State private var drawerOpen: Bool
    @GestureState private var drawerDragX: CGFloat = 0
    @State private var hwTopInset: CGFloat
    @State private var hwBottomInset: CGFloat
    @State private var screenWidth: CGFloat = 393
    @State private var loadedTabs: Set<AppTab> = [.chat]
    @State private var showProfile = false
    @State private var showModelPicker = false
    @State private var showSettings = false
    @State private var showSearchThreads = false
    @State private var showCalendarSheet = false
    @State private var keyboardVisible = false
    @Namespace private var avatarNS

    private static var currentWindowSafeArea: UIEdgeInsets {
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        let win = scenes.first(where: { $0.activationState == .foregroundActive })?.keyWindow
            ?? scenes.first?.windows.first(where: \.isKeyWindow)
            ?? scenes.first?.windows.first
        return win?.safeAreaInsets ?? .zero
    }

    init(initialDrawerOpen: Bool = false) {
        let insets = Self.currentWindowSafeArea
        _drawerOpen = State(initialValue: initialDrawerOpen)
        _hwTopInset = State(initialValue: insets.top)
        _hwBottomInset = State(initialValue: insets.bottom)
    }

    private var currentMood: NijikaAvatarMood {
        life.currentAvatarMood(focusActive: adhd.primarySession != nil)
    }

    private func drawerProgress(width: CGFloat) -> CGFloat {
        guard width > 0 else { return drawerOpen ? 1 : 0 }
        let base: CGFloat = drawerOpen ? width : 0
        let raw = (base + drawerDragX) / width
        return min(max(raw, 0), 1)
    }

    var body: some View {
        @Bindable var life = life
        let palette = life.palette(for: systemScheme)
        let hardwareTop = hwTopInset
        let hardwareBottom = hwBottomInset
        let drawerWidth = min(312, screenWidth * 0.80)
        let progress = drawerProgress(width: drawerWidth)

        ZStack(alignment: .leading) {
            // 独立硬件安全区探针：忽略键盘，恒定读取真实刘海/Home Indicator 几何，绝不阻断内部页面的原生键盘避让
            GeometryReader { hwGeo in
                Color.clear
                    .onAppear {
                        hwTopInset = hwGeo.safeAreaInsets.top
                        hwBottomInset = hwGeo.safeAreaInsets.bottom
                        if hwGeo.size.width > 0 { screenWidth = hwGeo.size.width }
                    }
                    .onChange(of: hwGeo.safeAreaInsets) { _, insets in
                        hwTopInset = insets.top
                        hwBottomInset = insets.bottom
                    }
                    .onChange(of: hwGeo.size.width) { _, w in
                        if w > 0 { screenWidth = w }
                    }
            }
            .ignoresSafeArea(.keyboard)
            .allowsHitTesting(false)

            // 全屏统一底画布（抽屉展开时承托舞台外露边角）
            (palette.isWallpaper ? HakoniwaTheme.warmBlack : palette.canvas)
                .ignoresSafeArea()

            // 1. 左侧导航抽屉（progress > 0 时即刻跟手显现，progress == 0 时完全卸载杜绝幽灵焦点）
            if progress > 0.001 {
                MuseDrawerView(
                    onSelectSpace: { kind in
                        closeDrawer()
                        life.stagePath = [.space(kind)]
                        Task { await life.loadSpace(kind) }
                    },
                    onClose: { closeDrawer() },
                    onOpenSettings: {
                        closeDrawer()
                        showSettings = true
                    },
                    onOpenSearch: {
                        closeDrawer()
                        showSearchThreads = true
                    },
                    onOpenProfile: {
                        closeDrawer()
                        showProfile = true
                    }
                )
                .frame(width: drawerWidth)
                .background((palette.isWallpaper ? HakoniwaTheme.warmBlack : palette.canvas).ignoresSafeArea())
                .opacity(Double(min(1, progress * 1.15)))
                .offset(x: -24 * (1 - progress))
            }

            // 2. 主舞台（保持单一视图身份；ignoresSafeArea 置于外层，确保未拉开抽屉时顶底安全区绝不裁切悬浮胶囊与圆形按钮）
            NavigationStack(path: $life.stagePath) {
                mainStageContent(hardwareBottom: hardwareBottom)
                    .toolbar(.hidden, for: .navigationBar)
                    .navigationDestination(for: StageNavRoute.self) { route in
                        switch route {
                        case let .space(kind):
                            secondarySpaceView(kind)
                        case let .t3Thread(target):
                            T3ThreadDetailView(target: target)
                                .environment(life)
                                .environment(\.hkPalette, palette)
                        }
                    }
            }
            .accessibilityHidden(progress > 0.5 || (life.activeLightbox != nil && life.activeChatSpacePeek == nil))
            .overlay(alignment: .leading) {
                if life.stagePath.isEmpty && !drawerOpen && life.activeLightbox == nil {
                    Color.clear
                        .frame(width: 18)
                        .padding(.top, hardwareTop + 64)
                        .padding(.bottom, hardwareBottom + 80)
                        .contentShape(Rectangle())
                        .gesture(drawerGesture(drawerWidth: drawerWidth, opening: true))
                }
            }
            .modifier(
                DrawerStageTransformModifier(
                    progress: progress,
                    drawerWidth: drawerWidth,
                    isLight: palette.isLight,
                    onTapClose: { closeDrawer() },
                    closeGesture: drawerGesture(drawerWidth: drawerWidth, opening: false)
                )
            )
            .ignoresSafeArea(.container)

            // 3. 原位全屏无框看图层（对齐 PinPix 与系统「照片」：点聊天图片原地展开、双指缩放、下滑跟手缩回，绝不跳新页）
            if life.activeChatSpacePeek == nil, let item = life.activeLightbox {
                HakoniwaImageLightbox(item: item) {
                    withAnimation(reduceMotion ? nil : .snappy(duration: 0.18, extraBounce: 0)) {
                        life.activeLightbox = nil
                    }
                }
                .zIndex(60)
                .transition(.opacity)
            }
        }
        .animation(reduceMotion ? nil : .snappy(duration: 0.18, extraBounce: 0), value: life.activeLightbox?.id)
        .environment(\.hkHardwareBottomInset, hardwareBottom)
        .onAppear {
            loadedTabs.insert(life.selectedTab)
        }
        .onChange(of: life.selectedTab) { _, next in
            loadedTabs.insert(next)
            hkDismissKeyboard()
            if next != .chat, VoiceDictationEngine.shared.isListening {
                _ = VoiceDictationEngine.shared.stopListening()
            }
        }
        .overlay(alignment: .top) {
            if let notice = life.actionNotice, !notice.isEmpty {
                Text(notice)
                    .hkFont(13.5, .medium)
                    .foregroundStyle(palette.inkButtonText)
                    .padding(.horizontal, 16)
                    .padding(.vertical, 9)
                    .background(palette.inkButtonFill, in: Capsule())
                    .shadow(color: .black.opacity(0.14), radius: 12, x: 0, y: 4)
                    .padding(.top, 92)
                    .transition(.move(edge: .top).combined(with: .opacity))
            }
        }
        .animation(reduceMotion ? nil : HakoniwaTheme.snappy, value: life.actionNotice)
        .environment(\.hkPalette, palette)
        .preferredColorScheme(palette.preferredColorScheme)
        .tint(palette.accent)
        .fullScreenCover(isPresented: $showProfile) {
            profileSheetContent(palette: palette)
        }
        .sheet(isPresented: $showSettings) {
            SettingsView()
                .environmentObject(model)
                .environment(life)
                .environmentObject(recorder)
                .environmentObject(watch)
                .environment(\.hkPalette, palette)
                .preferredColorScheme(palette.preferredColorScheme)
        }
        .sheet(isPresented: $showSearchThreads) {
            ChatThreadsSheet()
                .environment(life)
                .environment(\.hkPalette, palette)
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
        .sheet(isPresented: $showCalendarSheet) {
            NavigationStack {
                TodaySpaceView()
                    .toolbar {
                        ToolbarItem(placement: .cancellationAction) {
                            Button("关闭") { showCalendarSheet = false }
                        }
                    }
            }
            .environment(life)
            .environment(\.hkPalette, palette)
            .preferredColorScheme(palette.preferredColorScheme)
        }
        .sheet(isPresented: Binding(
            get: { life.activeSanctuarySlug != nil },
            set: { if !$0 { life.activeSanctuarySlug = nil } }
        )) {
            if let slug = life.activeSanctuarySlug {
                SanctuaryRunnerSheet(slug: slug)
                    .environment(life)
                    .environment(\.hkPalette, palette)
            }
        }
        .sheet(isPresented: Binding(
            get: { life.activeDeliverableID != nil },
            set: { if !$0 { life.activeDeliverableID = nil } }
        )) {
            if let did = life.activeDeliverableID {
                WorkshopDetailSheet(deliverableID: did)
                    .environment(life)
                    .environment(\.hkPalette, palette)
            }
        }
        .sheet(item: $life.t3QuickComposeRequest) { req in
            T3QuickComposeView(
                initialProject: req.project,
                initialEnvironmentId: req.environmentId,
                initialPrompt: req.initialPrompt
            )
            .environment(life)
            .environment(\.hkPalette, palette)
        }
        .fullScreenCover(item: $life.activeT3FullWorkbench) { target in
            T3WorkbenchFullScreenView(target: target)
                .environment(life)
                .environment(\.hkPalette, palette)
        }
        .sheet(item: $life.activeChatSpacePeek, onDismiss: {
            life.activeLightbox = nil
        }) { kind in
            ZStack {
                NavigationStack {
                    peekSpaceView(kind)
                        .toolbar {
                            ToolbarItem(placement: .cancellationAction) {
                                Button("关闭") {
                                    life.activeChatSpacePeek = nil
                                }
                            }
                        }
                }
                .accessibilityHidden(life.activeLightbox != nil)

                if let item = life.activeLightbox {
                    HakoniwaImageLightbox(item: item) {
                        withAnimation(reduceMotion ? nil : .snappy(duration: 0.18, extraBounce: 0)) {
                            life.activeLightbox = nil
                        }
                    }
                    .zIndex(60)
                    .transition(.opacity)
                }
            }
            .animation(reduceMotion ? nil : .snappy(duration: 0.18, extraBounce: 0), value: life.activeLightbox?.id)
            .environment(life)
            .environment(\.hkPalette, palette)
            .preferredColorScheme(palette.preferredColorScheme)
            .tint(palette.accent)
            .presentationDetents([.large])
            .presentationDragIndicator(.visible)
            .presentationCornerRadius(28)
        }
        .sheet(isPresented: $showModelPicker) {
            ChatModelPickerSheet()
                .environment(life)
                .environment(\.hkPalette, palette)
                .tint(palette.accent)
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
        .onChange(of: life.modalDismissTick) { _, _ in
            drawerOpen = false
            showProfile = false
            showModelPicker = false
            showSettings = false
            showSearchThreads = false
            showCalendarSheet = false
        }
        .onOpenURL { url in handleOpenURL(url) }
        .onContinueUserActivity(CSSearchableItemActionType) { activity in
            if let id = activity.userInfo?[CSSearchableItemActivityIdentifier] as? String,
               let url = URL(string: id) {
                handleOpenURL(url)
            }
        }
        .task {
            guard NSClassFromString("XCTestCase") == nil else { return }
            await life.connect(server: model.server, key: model.apiKey)
            async let chatModels: Void = life.loadChatModels()
            async let t3Preload: Void = life.loadT3OverviewIfNeeded()
            async let sensory: Void = model.refreshSensoryQueues()
            _ = await (chatModels, t3Preload, sensory)
            await consumePendingControlAction()
            syncLiveActivity()
        }
        .onChange(of: watch.watchRecording) { _, _ in syncLiveActivity() }
        .onChange(of: watch.watchBookmarksCount) { _, _ in syncLiveActivity() }
        .onChange(of: watch.watchNeedsAttention) { _, _ in syncLiveActivity() }
        .onChange(of: recorder.isRecording) { _, _ in syncLiveActivity() }
        .onChange(of: life.running) { _, _ in syncLiveActivity() }
        .onChange(of: life.t3Overview) { _, _ in syncLiveActivity() }
        .onChange(of: adhd.snapshot) { _, _ in syncLiveActivity() }
        .onReceive(NotificationCenter.default.publisher(for: SpeakToNijikaIntent.didQueueAction)) { _ in
            guard NSClassFromString("XCTestCase") == nil else { return }
            Task { await consumePendingControlAction() }
        }
        .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillShowNotification)) { _ in
            keyboardVisible = true
        }
        .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardWillHideNotification)) { _ in
            keyboardVisible = false
        }
        .onChange(of: scenePhase, initial: true) { _, p in
            guard p == .active, NSClassFromString("XCTestCase") == nil else { return }
            Task { await consumePendingControlAction() }
            Task { await adhd.refresh() }
            Task { await LiveActivityController.shared.reconcileRemoteStateIfNeeded() }
            syncLiveActivity()
        }
    }

    // MARK: - 主舞台（四页按需保活 ZStack 彻底根除 iOS 27 原生 UITabBar 双层幽灵胶囊 + 顶栏穿透状态栏 + 紧贴 Home Indicator 的唯一玻璃底栏）

    private func mainStageContent(hardwareBottom: CGFloat) -> some View {
        @Bindable var life = life
        let bottomClearance = MuseChromeMetrics.tabClearance(hardwareBottom: hardwareBottom)
        // 锁定态没有草稿或滚动位置需要保活，避免每个已访问页面都留下一个解锁入口。
        let mountedTabs = AppTab.allCases.filter { $0 == life.selectedTab || (life.owner && loadedTabs.contains($0)) }

        return ZStack(alignment: .bottom) {
            ZStack {
                ForEach(mountedTabs) { tab in
                    let active = (life.selectedTab == tab)
                    tabContent(for: tab, bottomClearance: bottomClearance)
                        .opacity(active ? 1 : 0)
                        .animation(reduceMotion ? nil : HakoniwaTheme.quick, value: active)
                        .transition(reduceMotion ? .identity : .opacity.animation(HakoniwaTheme.quick))
                        .allowsHitTesting(active)
                        .accessibilityHidden(!active)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .hkTopSafeAreaBar { topBar(for: life.selectedTab) }

            ZStack(alignment: .bottom) {
                Color.clear.allowsHitTesting(false)
                if !keyboardVisible {
                    MuseGlassTabBar(
                        selection: $life.selectedTab,
                        badgeTabs: life.t3AttentionCount > 0 ? [.workshop] : []
                    ) { _ in
                        if !life.stagePath.isEmpty {
                            withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                                life.stagePath = []
                            }
                        } else {
                            life.tabReselectTick += 1
                        }
                    }
                    .padding(.bottom, MuseChromeMetrics.tabBarBottomOffset(hardwareBottom: hardwareBottom))
                    .transition(.opacity)
                }
            }
            .animation(reduceMotion ? nil : .easeOut(duration: 0.16), value: keyboardVisible)
            .ignoresSafeArea(.all, edges: .bottom)
        }
    }

    @ViewBuilder
    private func tabContent(for tab: AppTab, bottomClearance: CGFloat) -> some View {
        switch tab {
        case .chat:
            SpaceChatView()
        case .today:
            MuseTodayView(onOpenCalendar: { showCalendarSheet = true })
                .safeAreaPadding(.bottom, bottomClearance)
        case .workshop:
            T3WorkshopTabView()
                .safeAreaPadding(.bottom, bottomClearance)
        }
    }

    private func topBar(for tab: AppTab) -> some View {
        let titleOverride: String?
        switch tab {
        case .chat:
            titleOverride = !life.isInMainThread ? (life.currentThread?.displayTitle ?? "新话题") : nil
        case .today:
            titleOverride = nil
        case .workshop:
            titleOverride = "工坊"
        }
        return MuseFloatingTopBar(
            mood: currentMood,
            avatarNamespace: avatarNS,
            avatarSourceID: "nijika-profile-avatar",
            titleOverride: titleOverride,
            onOpenDrawer: { openDrawer() },
            onOpenProfile: {
                hkDismissKeyboard()
                showProfile = true
            },
            modelBadge: life.chatModelBadge,
            onPickModel: (tab == .chat && life.owner) ? {
                hkDismissKeyboard()
                showModelPicker = true
            } : nil
        ) {
            topBarTrailingAction(for: tab)
        }
    }

    @ViewBuilder
    private func topBarTrailingAction(for tab: AppTab) -> some View {
        switch tab {
        case .chat:
            if life.owner {
                MuseCircleGlassButton(accessibility: "新开话题") {
                    Task { await life.startNewThread() }
                } label: {
                    Image(systemName: "square.and.pencil")
                        .font(.system(size: 17, weight: .regular))
                }
            } else {
                Color.clear.frame(width: 44, height: 44)
            }
        case .today:
            MuseCircleGlassButton(accessibility: "查看完整日历") {
                showCalendarSheet = true
            } label: {
                Image(systemName: "calendar")
                    .font(.system(size: 17, weight: .regular))
            }
        case .workshop:
            if life.owner {
                MuseCircleGlassButton(accessibility: "新开工坊会话") {
                    life.presentT3QuickCompose(environmentId: life.t3SelectedEnvFilter)
                } label: {
                    Image(systemName: "square.and.pencil")
                        .font(.system(size: 17, weight: .regular))
                }
            } else {
                Color.clear.frame(width: 44, height: 44)
            }
        }
    }

    @ViewBuilder
    private func profileSheetContent(palette: HakoniwaPalette) -> some View {
        NijikaProfileSheet()
            .environmentObject(model)
            .environment(life)
            .environmentObject(recorder)
            .environmentObject(watch)
            .environment(\.hkPalette, palette)
    }

    @ViewBuilder
    private func peekSpaceView(_ kind: MuseSpaceKind) -> some View {
        switch kind {
        case .atelier:
            AtelierSpaceView(presentedAsSheet: true)
        default:
            secondarySpaceView(kind)
        }
    }

    @ViewBuilder
    private func secondarySpaceView(_ kind: MuseSpaceKind) -> some View {
        switch kind {
        case .activity:
            ActivitySpaceView()
        case .today:
            TodaySpaceView()
        case .economy:
            EconomySpaceView()
        case .review:
            ReviewSpaceView()
        case .mail:
            MailSpaceView()
        case .projects:
            ProjectsSpaceView()
        case .sanctuary:
            SanctuarySpaceView()
        case .atelier:
            AtelierSpaceView()
        }
    }

    private func drawerGesture(drawerWidth: CGFloat, opening: Bool) -> some Gesture {
        DragGesture(minimumDistance: 12, coordinateSpace: .global)
            .updating($drawerDragX) { val, state, transaction in
                guard abs(val.translation.width) > abs(val.translation.height) else { return }
                transaction.disablesAnimations = true
                if opening {
                    state = max(0, val.translation.width)
                } else {
                    state = min(0, val.translation.width)
                }
            }
            .onEnded { val in
                guard abs(val.translation.width) > abs(val.translation.height) else { return }
                let base: CGFloat = drawerOpen ? drawerWidth : 0
                let projected = base + val.predictedEndTranslation.width
                let shouldOpen = projected > drawerWidth * 0.45
                if shouldOpen {
                    hkDismissKeyboard()
                }
                withAnimation(reduceMotion ? nil : HakoniwaTheme.panel) {
                    drawerOpen = shouldOpen
                }
            }
    }

    private func openDrawer() {
        hkDismissKeyboard()
        withAnimation(reduceMotion ? nil : HakoniwaTheme.panel) {
            drawerOpen = true
        }
    }

    private func closeDrawer() {
        withAnimation(reduceMotion ? nil : HakoniwaTheme.panel) {
            drawerOpen = false
        }
    }

    // MARK: - 外部深链、快捷指令与灵动岛

    private func handleOpenURL(_ url: URL) {
        let host = (url.host ?? "").lowercased()
        if host == "bookmark" {
            watch.flagCurrentWatchSegment()
            return
        }
        if host == "quick-capture" {
            Task { await startMainThreadDictation() }
            return
        }
        withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
            _ = life.handleDeepLink(url)
        }
    }

    private func syncLiveActivity() {
        LiveActivityController.shared.sync(
            watchRunning: watch.watchRecording || recorder.isRecording,
            needsAttention: watch.watchNeedsAttention,
            herRunning: life.running
        )
    }

    private func consumePendingControlAction() async {
        let defaults = UserDefaults(suiteName: SharedSpaceConstants.appGroupID)
        guard let action = Self.takePendingControlAction(from: defaults, isActive: scenePhase == .active) else { return }
        switch action {
        case "bookmark-watch":
            watch.flagCurrentWatchSegment()
        case SpeakToNijikaIntent.pendingAction:
            await startMainThreadDictation()
        case "quick-feed-text":
            if let text = defaults?.string(forKey: "hibi.pendingQuickFeedText"), !text.isEmpty {
                defaults?.removeObject(forKey: "hibi.pendingQuickFeedText")
                await life.sendQuickNoteFromWatch(text)
            }
        case "quick-feed-screenshot":
            life.morePath = []
            life.selectedTab = .chat
            let access = life.deskAccess
            await life.openMainThread()
            guard access == life.deskAccess, life.isInMainThread, let capture = ChatQuickCapture(life),
                  let data = await RecentScreenshotFetcher.fetchLatestScreenshotData() else { return }
            await capture.submit(data, to: life)
        default:
            break
        }
    }

    static func takePendingControlAction(from defaults: UserDefaults?, isActive: Bool) -> String? {
        guard isActive, let action = defaults?.string(forKey: "hibi.pendingControlAction"), !action.isEmpty else { return nil }
        defaults?.removeObject(forKey: "hibi.pendingControlAction")
        return action
    }

    private func startMainThreadDictation() async {
        let dictation = VoiceDictationEngine.shared
        if life.selectedTab != .chat || life.currentThread?.id != life.mainThread?.id {
            dictation.stopListening()
        }
        closeDrawer()
        life.dismissAllModals()
        life.stagePath = []
        life.selectedTab = .chat
        if life.mainThread == nil, life.currentThread?.pin != "main" {
            await life.ensureConnectedForBackground(server: model.server, key: model.apiKey)
        }
        await life.openMainThread(loadMessagesInBackground: true)
        guard let threadID = life.currentThread?.id, life.isInMainThread, life.selectedTab == .chat else { return }
        let baseDraft = life.draft
        var lastApplied = baseDraft
        await dictation.startListening { partial in
            guard life.selectedTab == .chat, life.destination == .chat, life.currentThread?.id == threadID else { return }
            guard !partial.isEmpty, life.draft == lastApplied else { return }
            let merged = SpaceComposerBar.mergeDictation(base: baseDraft, spoken: partial)
            life.draft = merged
            lastApplied = merged
        }
    }
}

/// 保持恒定单一路径类型（杜绝 if/else 破坏视图结构身份），progress == 0 时外扩 1000pt 零裁切，绝不切断状态栏或 Home Indicator。
private struct StageScreenClipShape: Shape {
    var cornerRadius: CGFloat

    var animatableData: CGFloat {
        get { cornerRadius }
        set { cornerRadius = newValue }
    }

    func path(in rect: CGRect) -> Path {
        if cornerRadius <= 0.01 {
            return Path(rect.insetBy(dx: -1000, dy: -1000))
        }
        return RoundedRectangle(cornerRadius: cornerRadius, style: .continuous).path(in: rect)
    }
}

/// 始终维持单一 content 身份树：progress == 0 时零裁切、零缩放、零偏移；展开时按全屏容器圆角平滑过渡且绝不重置 TabView 内部状态或破坏键盘安全区。
private struct DrawerStageTransformModifier<G: Gesture>: ViewModifier {
    let progress: CGFloat
    let drawerWidth: CGFloat
    let isLight: Bool
    let onTapClose: () -> Void
    let closeGesture: G

    func body(content: Content) -> some View {
        let active = progress > 0.001
        content
            .overlay {
                if active {
                    Color.black.opacity((isLight ? 0.07 : 0.26) * Double(progress))
                        .ignoresSafeArea(.container)
                        .contentShape(Rectangle())
                        .onTapGesture { onTapClose() }
                        .gesture(closeGesture)
                }
            }
            .clipShape(StageScreenClipShape(cornerRadius: active ? 32 * progress : 0))
            .ignoresSafeArea(.container)
            .shadow(
                color: active ? .black.opacity((isLight ? 0.10 : 0.34) * Double(progress)) : .clear,
                radius: 18,
                x: -6,
                y: 0
            )
            .scaleEffect(active ? (1.0 - 0.04 * progress) : 1.0, anchor: .leading)
            .offset(x: active ? (drawerWidth * progress) : 0)
    }
}
