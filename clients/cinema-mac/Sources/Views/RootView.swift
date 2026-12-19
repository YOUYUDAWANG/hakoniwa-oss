import AppKit
import SwiftUI

/// 影厅 macOS 根视图：
/// - 整页暖黑画布 + 保活海报墙（进详情页返回不丢滚动位置）+ 无撞顶悬浮导航层；
/// - 拖拽窗口区严格仅放在顶栏中间空白 Spacer，绝不垫在按钮下方抢点击；
/// - 通过 AppKit 本地键盘监听（`NSEvent.addLocalMonitorForEvents`）保证 Esc 返回上一层、`/` 聚焦搜索、`Return` 播放、`M` 标已看在任何焦点状态下 100% 生效。
struct RootView: View {
    @Environment(CinemaStore.self) private var store
    @FocusState private var searchFocused: Bool
    @State private var isWindowFullscreen = false
    @State private var keyMonitor: Any?
    @State private var gestureMonitor: Any?
    @State private var swipeAccumX: CGFloat = 0
    @State private var swipeTriggered = false
    @State private var wallScrollState = WallScrollState()
    @State private var mountedDiscover = false
    @State private var mountedSchedule = false
    @State private var mountedIngest = false

    private var showingDetail: Bool { !store.detailStack.isEmpty || store.discovery.selected != nil }
    private var showingPosterWall: Bool {
        switch store.activeSection {
        case .continueWatching, .library: return true
        case .discover, .schedule, .ingest: return false
        }
    }

    private var backBreadcrumbLabel: String {
        if store.detailPerson != nil {
            return "返回影片"
        }
        if store.discovery.person != nil {
            return "返回作品"
        }
        if !store.detailStack.isEmpty {
            if store.detailStack.count > 1 { return "返回上一部" }
            if store.discovery.selected != nil { return "返回探索" }
            switch store.activeSection {
            case .discover: return "返回探索"
            case .schedule: return "返回追番"
            case .ingest: return "返回入库"
            case .continueWatching, .library: return "返回影库"
            }
        }
        if store.discovery.selected != nil {
            return store.activeSection == .schedule ? "返回追番" : "返回探索"
        }
        return "返回"
    }

    var body: some View {
        @Bindable var store = store
        Group {
            if store.isSignedIn {
                mainWorkspace
            } else {
                LoginView()
            }
        }
        .background(CinemaTheme.canvas)
        .onChange(of: store.searchFocusRequest) { _, _ in
            if store.isSignedIn && !showingDetail && (showingPosterWall || store.activeSection == .discover || store.activeSection == .schedule) {
                searchFocused = true
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: NSWindow.didEnterFullScreenNotification)) { _ in
            isWindowFullscreen = true
        }
        .onReceive(NotificationCenter.default.publisher(for: NSWindow.didExitFullScreenNotification)) { _ in
            isWindowFullscreen = false
        }
        .onChange(of: store.activeSection, initial: true) { _, sec in
            switch sec {
            case .discover: mountedDiscover = true
            case .schedule: mountedSchedule = true
            case .ingest: mountedIngest = true
            case .continueWatching, .library: break
            }
        }
        .onAppear {
            installKeyMonitorIfNeeded()
            installGestureMonitorIfNeeded()
        }
        .onDisappear {
            if let monitor = keyMonitor {
                NSEvent.removeMonitor(monitor)
                keyMonitor = nil
            }
            if let g = gestureMonitor {
                NSEvent.removeMonitor(g)
                gestureMonitor = nil
            }
        }
    }

    private func canNavigateBack() -> Bool {
        showingDetail || (store.activeSection == .schedule && store.discovery.archiveOpen)
    }

    private func performNavigateBack() {
        if showingDetail {
            store.popDetail()
        } else if store.activeSection == .schedule && store.discovery.archiveOpen {
            store.discovery.archiveOpen = false
        }
    }

    /// 触控板双指横向滑回 + 鼠标侧键返回（严格避免干扰横向滚动栏，仅在详情页/人物墙/历季番剧激活）。
    private func installGestureMonitorIfNeeded() {
        guard gestureMonitor == nil else { return }
        gestureMonitor = NSEvent.addLocalMonitorForEvents(matching: [.scrollWheel, .otherMouseUp]) { event in
            guard let keyWin = NSApp.keyWindow,
                  !(keyWin is CinemaPlaybackWindow),
                  keyWin.sheetParent == nil,
                  keyWin.attachedSheet == nil,
                  store.isSignedIn,
                  !store.showCommandPalette,
                  store.quickLookCard == nil else {
                return event
            }
            if event.type == .otherMouseUp {
                if event.buttonNumber == 3 && canNavigateBack() {
                    performNavigateBack()
                    return nil
                }
                return event
            }
            guard canNavigateBack(), event.momentumPhase == [] else { return event }
            if event.phase == .began {
                swipeAccumX = 0
                swipeTriggered = false
            } else if event.phase == .changed && !swipeTriggered {
                let dx = event.scrollingDeltaX
                let dy = event.scrollingDeltaY
                if abs(dx) > abs(dy) * 1.4 {
                    swipeAccumX += dx
                    // macOS 自然滚动下双指向右轻扫（dx > 0）返回上一页
                    if swipeAccumX > 92 {
                        swipeTriggered = true
                        performNavigateBack()
                        return nil
                    }
                } else if abs(dy) > 12 {
                    swipeAccumX = 0
                }
            } else if event.phase == .ended || event.phase == .cancelled {
                swipeAccumX = 0
                swipeTriggered = false
            }
            return event
        }
    }

    private func installKeyMonitorIfNeeded() {
        guard keyMonitor == nil else { return }
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            // 仅拦截主影厅窗口按键；播放窗口拥有独立键盘处理；弹出 Sheet 或命令面板时不穿透操控背后页面
            guard let keyWin = NSApp.keyWindow,
                  !(keyWin is CinemaPlaybackWindow),
                  keyWin.sheetParent == nil,
                  keyWin.attachedSheet == nil,
                  store.isSignedIn,
                  !store.showCommandPalette else {
                return event
            }
            let mods = event.modifierFlags.intersection([.command, .option, .control, .shift])
            let textView = keyWin.firstResponder as? NSTextView
            let isTyping = textView != nil

            // Esc（keyCode 53）：中文/日文输入法正在组词时先交给 IME 取消候选，绝不踢飞焦点或清空搜索
            if event.keyCode == 53 && mods.isEmpty {
                if let textView {
                    if textView.hasMarkedText() {
                        return event
                    }
                    searchFocused = false
                    keyWin.makeFirstResponder(nil)
                    return nil
                }
                if store.quickLookCard != nil {
                    withAnimation(.easeOut(duration: 0.14)) { store.quickLookCard = nil }
                    return nil
                }
                if store.showNijikaDrawer {
                    withAnimation(.easeOut(duration: 0.18)) {
                        store.showNijikaDrawer = false
                    }
                    return nil
                }
                if showingDetail {
                    store.popDetail()
                    return nil
                }
                if store.activeSection == .schedule && store.discovery.archiveOpen {
                    store.discovery.archiveOpen = false
                    return nil
                }
                if store.focusedWallCardID != nil {
                    store.focusedWallCardID = nil
                    return nil
                }
                if store.activeSection == .schedule && !store.scheduleSearchQuery.isEmpty {
                    store.scheduleSearchQuery = ""
                    return nil
                }
                if !store.searchText.isEmpty {
                    store.scheduleSearch("")
                    return nil
                }
                return event
            }

            // 正在输入框打字或按下修饰键时不截获字符快捷键
            guard !isTyping, mods.isEmpty else { return event }

            // 空格（keyCode 49）：在海报墙呼出 / 关闭 QuickLook 速览卡
            if event.keyCode == 49 {
                if store.quickLookCard != nil {
                    withAnimation(.easeOut(duration: 0.14)) { store.quickLookCard = nil }
                    return nil
                }
                if !showingDetail && showingPosterWall {
                    let cards = store.currentPosterWallCards
                    let target = store.focusedWallCardID.flatMap { id in cards.first(where: { $0.id == id }) }
                        ?? store.heroCard
                        ?? cards.first
                    if let target {
                        withAnimation(.easeOut(duration: 0.14)) { store.quickLookCard = target }
                        return nil
                    }
                }
            }

            // 方向键（左 123 / 右 124 / 下 125 / 上 126）：海报墙网格键盘导航
            if !showingDetail && showingPosterWall && store.quickLookCard == nil {
                let cards = store.currentPosterWallCards
                if !cards.isEmpty {
                    let cols = max(1, wallScrollState.columnCount)
                    switch event.keyCode {
                    case 123: store.moveWallFocus(delta: -1, cards: cards); return nil
                    case 124: store.moveWallFocus(delta: 1, cards: cards); return nil
                    case 125: store.moveWallFocus(delta: cols, cards: cards); return nil
                    case 126: store.moveWallFocus(delta: -cols, cards: cards); return nil
                    default: break
                    }
                }
            }

            // `/` 聚焦当前页搜索（详情页时直接拉起 ⌘K 全局搜）
            if event.charactersIgnoringModifiers == "/" {
                if showingDetail {
                    withAnimation(.easeOut(duration: 0.14)) { store.showCommandPalette = true }
                } else {
                    store.requestSearchFocus()
                }
                return nil
            }
            // Return / Enter：优先打开键盘聚焦卡片；否则仅当 Hero 仍在视野内才播放，杜绝深滚后盲播
            if event.keyCode == 36 || event.keyCode == 76 {
                if let ql = store.quickLookCard {
                    store.quickLookCard = nil
                    store.playPrimary(card: ql)
                    return nil
                }
                if showingDetail, store.detailPerson == nil, let d = store.currentDetail {
                    let targetID = d.type == "Series" ? (d.next?.id ?? d.episodes.first?.id ?? d.id) : d.id
                    let srcID = d.type == "Series" ? "" : (store.selectedVersionID ?? d.versions.first(where: \.selected)?.id ?? "")
                    Task { await store.playItem(id: targetID, sourceID: srcID) }
                    return nil
                }
                if !showingDetail, showingPosterWall {
                    if let focusedID = store.focusedWallCardID,
                       let card = store.currentPosterWallCards.first(where: { $0.id == focusedID }) {
                        store.openDetail(itemID: card.detailTargetID)
                        return nil
                    }
                    if wallScrollState.isHeroVisible, let hero = store.heroCard {
                        store.playPrimary(card: hero)
                        return nil
                    }
                }
            }
            // M 切换详情页已看状态
            if event.charactersIgnoringModifiers?.lowercased() == "m", showingDetail, store.detailPerson == nil, let d = store.currentDetail {
                Task { await store.setPlayed(itemID: d.id, played: !d.progress.played) }
                return nil
            }
            return event
        }
    }

    private var mainWorkspace: some View {
        ZStack(alignment: .top) {
            // 全 Tab 视图延迟挂载后常驻保活：在影库 / 探索 / 追番 / 入库之间来回切换均保留滚位、筛选与周次！
            PosterWallView(scrollState: wallScrollState)
                .opacity(showingPosterWall && !showingDetail ? 1 : 0)
                .allowsHitTesting(showingPosterWall && !showingDetail)
                .accessibilityHidden(!showingPosterWall || showingDetail)

            if mountedSchedule {
                ScheduleView()
                    .opacity(store.activeSection == .schedule && !showingDetail ? 1 : 0)
                    .allowsHitTesting(store.activeSection == .schedule && !showingDetail)
                    .accessibilityHidden(store.activeSection != .schedule || showingDetail)
            }
            if mountedDiscover {
                DiscoveryView(shelf: store.discovery.explore)
                    .opacity(store.activeSection == .discover && !showingDetail ? 1 : 0)
                    .allowsHitTesting(store.activeSection == .discover && !showingDetail)
                    .accessibilityHidden(store.activeSection != .discover || showingDetail)
            }
            if mountedIngest {
                MediaIngestView()
                    .opacity(store.activeSection == .ingest && !showingDetail ? 1 : 0)
                    .allowsHitTesting(store.activeSection == .ingest && !showingDetail)
                    .accessibilityHidden(store.activeSection != .ingest || showingDetail)
            }

            if !store.detailStack.isEmpty {
                ItemDetailView()
                    .id(store.detailStack.last ?? "")
                    .transition(.opacity)
            } else if let item = store.discovery.selected {
                ExploreDetailView(preview: item)
                    .id(item.path)
                    .transition(.opacity)
            }

            // 顶部悬浮导航层（与左上角交通灯齐平在标题栏高度，仅空白 Spacer 响应拖动窗口）
            floatingTopBar
                .padding(.top, 10)
                .padding(.leading, isWindowFullscreen ? 20 : 82)
                .padding(.trailing, 20)
                .frame(height: 54, alignment: .top)
                .ignoresSafeArea(edges: .top)

            // 防前缀污染最近搜索条（仅在海报墙前台且搜索聚焦为空时浮现，详情页绝不穿帮）
            if showingPosterWall && !showingDetail && searchFocused && store.searchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && !store.recentSearches.isEmpty {
                HStack {
                    Spacer()
                    recentSearchStrip
                }
                .padding(.top, 52)
                .padding(.trailing, 102)
            }

            // 悬浮光学玻璃「问虹夏」侧栏（悬停于顶栏下方，绝不遮挡顶栏导航，亦不挤压海报墙）
            if store.showNijikaDrawer {
                HStack(spacing: 0) {
                    Spacer()
                    CinemaNijikaView()
                        .frame(width: 364)
                        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                        .padding(.top, 60)
                        .padding(.trailing, 14)
                        .padding(.bottom, 14)
                }
                .transition(.move(edge: .trailing).combined(with: .opacity))
                .zIndex(20)
            }

            // 空格 QuickLook 速览浮层
            if let qlCard = store.quickLookCard {
                CinemaQuickLookOverlay(card: qlCard)
                    .transition(.opacity)
                    .zIndex(30)
            }

            // 全局 ⌘K 统一搜索面板
            if store.showCommandPalette {
                CinemaCommandPalette()
                    .transition(.opacity)
                    .zIndex(40)
            }

            // 底部悬浮带动作按钮 Toast（支持撤销 / 重试 / 去片库看）
            if let toast = store.toast {
                VStack {
                    Spacer()
                    HStack(spacing: 10) {
                        Image(systemName: toast.isError ? "exclamationmark.circle.fill" : "checkmark.circle.fill")
                            .foregroundStyle(toast.isError ? CinemaTheme.danger : CinemaTheme.emerald)
                        Text(verbatim: toast.message)
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(CinemaTheme.primary)
                        if let label = toast.actionLabel, let act = toast.action {
                            Button(label) {
                                act()
                                store.dismissToast()
                            }
                            .font(.system(size: 12.5, weight: .semibold))
                            .foregroundStyle(CinemaTheme.amberGlow)
                            .buttonStyle(CinemaTactileButtonStyle())
                            .padding(.leading, 4)
                        }
                    }
                    .padding(.horizontal, 16)
                    .padding(.vertical, 10)
                    .cinemaNavGlassCapsule()
                    .shadow(color: .black.opacity(0.42), radius: 14, y: 6)
                    .padding(.bottom, 22)
                }
                .zIndex(50)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var recentSearchStrip: some View {
        HStack(spacing: 6) {
            Image(systemName: "clock.arrow.circlepath")
                .font(.system(size: 11))
                .foregroundStyle(CinemaTheme.tertiary)
                .padding(.leading, 4)

            ForEach(store.recentSearches.prefix(6), id: \.self) { term in
                Button {
                    store.clearDetailState()
                    if !showingPosterWall {
                        store.selectSection(store.lastLibrarySection)
                    }
                    store.scheduleSearch(term)
                    store.submitSearchImmediately()
                } label: {
                    Text(verbatim: term)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(CinemaTheme.primary.opacity(0.9))
                        .lineLimit(1)
                        .padding(.horizontal, 9)
                        .padding(.vertical, 4)
                        .background(Color.white.opacity(0.09), in: Capsule())
                        .contentShape(Capsule())
                }
                .buttonStyle(CinemaTactileButtonStyle())
            }

            Button("清除") {
                store.clearRecentSearches()
            }
            .font(.system(size: 11, weight: .medium))
            .foregroundStyle(CinemaTheme.tertiary)
            .padding(.horizontal, 6)
            .buttonStyle(CinemaTactileButtonStyle())
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .cinemaNavGlassCapsule()
        .shadow(color: .black.opacity(0.36), radius: 12, y: 5)
    }

    private var floatingTopBar: some View {
        HStack(spacing: 10) {
            // 返回按钮（带来源面包屑，支持触控板双指右滑 / ⌘[ / 鼠标侧键返回）
            if showingDetail {
                Button {
                    store.popDetail()
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "chevron.left")
                            .font(.system(size: 12, weight: .semibold))
                        Text(backBreadcrumbLabel)
                            .font(.system(size: 12.5, weight: .medium))
                    }
                    .foregroundStyle(CinemaTheme.primary)
                    .padding(.horizontal, 12)
                    .frame(height: 32)
                    .cinemaNavGlassCapsule(interactive: true)
                }
                .buttonStyle(CinemaTactileButtonStyle())
                .help("返回上一页（⌘[ 或双指右滑）")
            }

            // 顶级功能胶囊：影库 / 探索 / 追番
            HStack(spacing: 2) {
                topNavButton("影库", icon: "film", active: isLibraryActive) {
                    store.clearDetailState()
                    store.discovery.close()
                    if !showingPosterWall {
                        store.selectSection(store.lastLibrarySection)
                    }
                }
                topNavButton("探索", icon: "safari", active: !showingDetail && store.activeSection == .discover) {
                    store.selectSection(.discover)
                }
                topNavButton("追番", icon: "calendar", active: !showingDetail && store.activeSection == .schedule) {
                    if store.activeSection == .schedule && !showingDetail { store.discovery.archiveOpen = false }
                    store.selectSection(.schedule)
                }
            }
            .padding(3)
            .cinemaNavGlassCapsule()

            // 仅空白间隙负责窗口拖动与双击最大化，彻底杜绝抢占左右按钮的点击事件
            WindowDragSpacer()
                .frame(minWidth: 12, maxWidth: .infinity, maxHeight: 32)
                .layoutPriority(-1)

            // 正在播放回归胶囊（播放窗开启时主窗一眼可见，点击立即唤回播放窗）
            if let playing = store.nowPlayingTitle, !playing.isEmpty {
                Button {
                    store.bringPlayerToFront()
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: store.nowPlayingPaused ? "pause.fill" : "play.fill")
                            .font(.system(size: 10.5))
                            .foregroundStyle(CinemaTheme.amberGlow)
                        Text(verbatim: playing)
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(CinemaTheme.primary)
                            .lineLimit(1)
                            .frame(maxWidth: store.showNijikaDrawer ? 104 : 160)
                    }
                    .padding(.horizontal, 12)
                    .frame(height: 32)
                    .cinemaNavGlassCapsule(interactive: true)
                }
                .buttonStyle(CinemaTactileButtonStyle())
                .help("回到正在播放的视频窗口")
            }

            // 进行中入库任务低存在感指示胶囊（仅存在活跃任务时才轻柔浮现）
            if store.activeIngestCount > 0 && store.activeSection != .ingest {
                Button {
                    store.selectSection(.ingest)
                } label: {
                    HStack(spacing: 6) {
                        Circle()
                            .fill(CinemaTheme.amberGlow)
                            .frame(width: 6, height: 6)
                        Text("入库 \(store.activeIngestCount)")
                            .font(.system(size: 12, weight: .medium))
                            .monospacedDigit()
                            .foregroundStyle(CinemaTheme.primary)
                    }
                    .padding(.horizontal, 11)
                    .frame(height: 32)
                    .cinemaNavGlassCapsule(interactive: true)
                }
                .buttonStyle(CinemaTactileButtonStyle())
                .help("查看进行中的入库任务（⌘4）")
            }

            // 单一语境搜索胶囊（收敛影库 / 探索 / 追番与 ⌘K 全局直达，彻底告别右上角双放大镜打架）
            unifiedTopSearchCapsule

            // 低存在感小夏入口：仅保留素色轻图标，不抢画面视觉，按需点击或 ⇧⌘N 呼出
            Button {
                withAnimation(.easeOut(duration: 0.18)) {
                    store.showNijikaDrawer.toggle()
                }
            } label: {
                Image(systemName: store.showNijikaDrawer ? "bubble.left.fill" : "bubble.left")
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(store.showNijikaDrawer ? .black : CinemaTheme.tertiary)
                    .frame(width: 32, height: 32)
                    .background(
                        store.showNijikaDrawer ? Color.white.opacity(0.92) : Color.white.opacity(0.08),
                        in: Circle()
                    )
                    .overlay(Circle().strokeBorder(CinemaTheme.hairline, lineWidth: 0.6))
                    .contentShape(Circle())
            }
            .buttonStyle(CinemaTactileButtonStyle())
            .help("问虹夏（⇧⌘N）")

            // 账户与刷新菜单（使用原生 NSMenu 胶囊按钮，保真玻璃圆环）
            CinemaPopupMenu(alignTrailing: true) {
                var items: [CinemaMenuEntry] = []
                if let name = store.me?.name, !name.isEmpty {
                    items.append(.label("已登录：\(name)"))
                }
                items.append(.label(store.serverURL))
                items.append(.divider)
                items.append(.item(title: "资源与入库任务") { store.selectSection(.ingest) })
                items.append(.item(title: "刷新当前页") { Task { await store.refreshCurrentView() } })
                items.append(.item(title: "刷新片库") { Task { await store.triggerIngest(refreshOnly: true) } })
                items.append(.divider)
                items.append(.item(title: "退出登录", destructive: true) { store.signOut() })
                return items
            } label: {
                Image(systemName: "person.crop.circle")
                    .font(.system(size: 15))
                    .foregroundStyle(CinemaTheme.primary.opacity(0.85))
                    .frame(width: 32, height: 32)
                    .cinemaNavGlassCapsule(interactive: true)
            }
        }
    }

    @ViewBuilder
    private var unifiedTopSearchCapsule: some View {
        if !showingDetail && showingPosterWall {
            inlineSearchCapsule(
                icon: store.isSearchDirectLink ? "link" : "magnifyingglass",
                iconAccent: store.isSearchDirectLink,
                placeholder: "搜索影库…",
                text: Binding(
                    get: { store.searchText },
                    set: { val in
                        store.clearDetailState()
                        store.discovery.close()
                        if !showingPosterWall {
                            store.activeSection = store.lastLibrarySection
                        }
                        store.scheduleSearch(val)
                    }
                ),
                onSubmit: { store.submitSearchImmediately() },
                onClear: { store.scheduleSearch("") }
            )
        } else if !showingDetail && (store.activeSection == .discover || (store.activeSection == .schedule && store.discovery.archiveOpen)) {
            let activeShelf = (store.activeSection == .schedule && store.discovery.archiveOpen)
                ? store.discovery.archive
                : store.discovery.explore
            inlineSearchCapsule(
                icon: "magnifyingglass",
                iconAccent: false,
                placeholder: store.discovery.archiveOpen ? "搜这一季番剧…" : "搜\(activeShelf.filter.kind.label)作品…",
                text: Binding(
                    get: { activeShelf.draft },
                    set: { val in
                        activeShelf.draft = val
                        if val.isEmpty { activeShelf.filter.query = "" }
                    }
                ),
                onSubmit: {
                    activeShelf.filter.query = activeShelf.draft.trimmingCharacters(in: .whitespacesAndNewlines)
                },
                onClear: {
                    activeShelf.draft = ""
                    activeShelf.filter.query = ""
                }
            )
        } else if !showingDetail && store.activeSection == .schedule {
            inlineSearchCapsule(
                icon: "magnifyingglass",
                iconAccent: false,
                placeholder: "搜本周或在追番名…",
                text: Binding(
                    get: { store.scheduleSearchQuery },
                    set: { store.scheduleSearchQuery = $0 }
                ),
                onSubmit: {},
                onClear: { store.scheduleSearchQuery = "" }
            )
        } else {
            Button {
                withAnimation(.easeOut(duration: 0.14)) {
                    store.showCommandPalette = true
                }
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "magnifyingglass")
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(CinemaTheme.secondary)
                    Text("全局搜索…")
                        .font(.system(size: 12.5))
                        .foregroundStyle(CinemaTheme.tertiary)
                    Spacer(minLength: 10)
                    Text("⌘K")
                        .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(CinemaTheme.tertiary)
                }
                .padding(.horizontal, 12)
                .frame(width: 176, height: 32)
                .cinemaNavGlassCapsule(interactive: true)
            }
            .buttonStyle(CinemaTactileButtonStyle())
            .help("全局统一搜索（⌘K）：影库、追番、全网探索与链接一站直达")
        }
    }

    private func inlineSearchCapsule(
        icon: String,
        iconAccent: Bool,
        placeholder: String,
        text: Binding<String>,
        onSubmit: @escaping () -> Void,
        onClear: @escaping () -> Void
    ) -> some View {
        let hasText = !text.wrappedValue.isEmpty
        return HStack(spacing: 7) {
            Image(systemName: icon)
                .font(.system(size: 12))
                .foregroundStyle(iconAccent ? CinemaTheme.amberGlow : CinemaTheme.secondary)
            TextField(placeholder, text: text)
                .textFieldStyle(.plain)
                .font(.system(size: 12.5))
                .frame(width: searchFocused || hasText ? 196 : 154)
                .focused($searchFocused)
                .onSubmit(onSubmit)

            if hasText {
                Button(action: onClear) {
                    Image(systemName: "xmark.circle.fill")
                        .font(.system(size: 12))
                        .foregroundStyle(CinemaTheme.tertiary)
                }
                .buttonStyle(CinemaTactileButtonStyle())
            } else {
                Button {
                    withAnimation(.easeOut(duration: 0.14)) {
                        store.showCommandPalette = true
                    }
                } label: {
                    Text("⌘K")
                        .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(CinemaTheme.tertiary)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 2)
                        .background(Color.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 4, style: .continuous))
                }
                .buttonStyle(CinemaTactileButtonStyle())
                .help("打开全局统一搜索（⌘K）")
            }
        }
        .padding(.horizontal, 12)
        .frame(height: 32)
        .cinemaNavGlassCapsule()
    }

    private var isLibraryActive: Bool {
        if showingDetail { return false }
        switch store.activeSection {
        case .continueWatching, .library: return true
        case .discover, .schedule, .ingest: return false
        }
    }

    private func topNavButton(_ title: String, icon: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 5) {
                Image(systemName: icon).font(.system(size: 11.5))
                Text(title).font(.system(size: 12.5, weight: active ? .semibold : .regular))
            }
            .foregroundStyle(active ? .black : CinemaTheme.primary.opacity(0.84))
            .padding(.horizontal, 12)
            .frame(height: 26)
            .background(active ? Color.white : Color.clear, in: Capsule())
            .contentShape(Capsule())
        }
        .buttonStyle(CinemaTactileButtonStyle())
    }
}

/// 仅放在顶栏中间空白区域的拖动视图：绝不覆盖按钮，单击拖动窗口、双击按系统偏好缩放/最小化。
struct WindowDragSpacer: NSViewRepresentable {
    func makeNSView(context: Context) -> NSView { DragView() }
    func updateNSView(_ nsView: NSView, context: Context) {}

    private final class DragView: NSView {
        override var mouseDownCanMoveWindow: Bool { true }
        override func mouseDown(with event: NSEvent) {
            if event.clickCount == 2 {
                let action = UserDefaults.standard.string(forKey: "AppleActionOnDoubleClick") ?? "Maximize"
                if action == "Minimize" {
                    window?.miniaturize(nil)
                } else if action == "Maximize" {
                    window?.zoom(nil)
                }
            } else {
                window?.performDrag(with: event)
            }
        }
    }
}
