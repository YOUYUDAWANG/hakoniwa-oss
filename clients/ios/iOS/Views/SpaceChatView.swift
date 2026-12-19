import SwiftUI
import UIKit

/// Muse 1:1 主对话视图：极简软灰/墨色对话气泡（壁纸态保留无框浮字）+ 隐藏 AI 工具标签与时间戳（收进长按菜单）+ 悬浮玻璃底栏之上单行输入胶囊。
struct SpaceChatView: View {
    @Environment(\.scenePhase) private var scenePhase
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.hkHardwareBottomInset) private var hardwareBottom
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    @State private var pinnedToBottom = true
    @State private var userScrolling = false
    @State private var showJumpToBottom = false
    @State private var hasUnseenBelow = false
    @State private var workExpanded = false

    private struct ScrollBottomMetrics: Equatable {
        var atBottom: Bool
        var farFromBottom: Bool
    }

    var body: some View {
        GeometryReader { chatGeo in
            let currentBottom = chatGeo.safeAreaInsets.bottom
            let tabTop = MuseChromeMetrics.tabBarTopFromScreenBottom(hardwareBottom: hardwareBottom)
            let composerBottom = max(8, tabTop + 8 - currentBottom)

            ZStack {
                MusePageBackdrop(isEmptyMainChat: life.messages.isEmpty && life.liveTurn == nil)

                if !life.owner {
                    lockedPlaceholder
                } else {
                    VStack(spacing: 0) {
                        if let work = life.workingCreation {
                            let height = chatGeo.size.height
                            ChatWorkPane(item: work, expanded: $workExpanded)
                                .id(work.id)
                                .frame(height: workExpanded ? max(132, min(height * 0.70, height - 210))
                                                            : min(360, max(132, height * 0.40)))
                        }
                        messageStream
                    }
                }
            }
            .hkBottomSafeAreaBar {
                if life.owner {
                    VStack(spacing: 6) {
                        if let err = life.error, !err.isEmpty {
                            bottomErrorRetryRow(err)
                                .padding(.horizontal, 16)
                                .transition(.move(edge: .bottom).combined(with: .opacity))
                        }
                        SpaceComposerBar()
                    }
                    .padding(.bottom, composerBottom)
                    .animation(reduceMotion ? nil : HakoniwaTheme.snappy, value: life.error)
                }
            }
        }
        .onChange(of: life.workingCreation?.id) { _, _ in workExpanded = false }
        .task(id: life.owner && life.chatTimelineVisible) {
            guard life.owner, life.chatTimelineVisible else { return }
            await life.ensureChatThreadLoaded()
        }
        .onChange(of: life.chatTimelineVisible) { _, visible in
            guard visible, scenePhase == .active, life.currentThread != nil else { return }
            Task { await life.pollActiveThreadSilently() }
        }
        .task(id: [life.currentThread?.id, life.presentationThreadID]) {
            guard let tid = life.currentThread?.id else { return }
            while !Task.isCancelled && life.currentThread?.id == tid {
                let updating = life.pendingFollowupThreadID == tid || life.presentationThreadID == tid
                try? await Task.sleep(for: .seconds(updating ? 2.5 : 10.0))
                guard !Task.isCancelled, scenePhase == .active, life.owner, !life.running, life.currentThread?.id == tid else { continue }
                await life.pollActiveThreadSilently()
            }
        }
    }

    // MARK: - 未解锁态

    private var lockedPlaceholder: some View {
        VStack(spacing: 16) {
            Spacer()
            HakoniwaMark(size: 48, accent: palette.accent)
            Text("箱庭")
                .hkFont(24, .bold)
                .kerning(-0.4)
                .foregroundStyle(palette.inkPrimary)
                .spaceTextHalo()
            Text("解锁后开始对话与同步日程。")
                .hkFont(15)
                .foregroundStyle(palette.inkSecondary)
                .spaceTextHalo()
            Button {
                HibiHaptics.light()
                Task { await life.loginWithPasskey() }
            } label: {
                HStack(spacing: 8) {
                    Image(systemName: "faceid")
                    Text("解锁进入")
                }
                .hkFont(15, .semibold)
                .foregroundStyle(palette.accentInk)
                .padding(.horizontal, 24)
                .frame(minHeight: 46)
                .background(palette.accent, in: Capsule())
            }
            .buttonStyle(HakoniwaPressStyle())
            .padding(.top, 4)
            Spacer()
        }
        .padding(.horizontal, 24)
    }

    private func noticeLine(_ text: String, color: Color) -> some View {
        Text(text)
            .hkFont(13, .medium)
            .foregroundStyle(color)
            .padding(.horizontal, 20)
            .padding(.bottom, 6)
            .frame(maxWidth: .infinity, alignment: .leading)
            .spaceTextHalo()
    }

    private func bottomErrorRetryRow(_ err: String) -> some View {
        let canResendDraft = !life.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !life.pendingAttachments.isEmpty
        let failedAssistantID = life.messages.last(where: { $0.role == "assistant" && $0.status == "failed" })?.id
        return HStack(spacing: 10) {
            Image(systemName: "wifi.exclamationmark")
                .hkFont(13, .semibold)
                .foregroundStyle(palette.coral)
            Text(err)
                .hkFont(13, .medium)
                .foregroundStyle(palette.coral)
                .lineLimit(2)
            Spacer(minLength: 4)
            if !life.running, canResendDraft || failedAssistantID != nil {
                SpaceActionPill(label: "重发", style: .primary) {
                    Task {
                        if canResendDraft {
                            await life.sendMessageOrSteer()
                        } else if let aid = failedAssistantID {
                            await life.regenerateMessage(aid)
                        }
                    }
                }
            }
            Button {
                HibiHaptics.light()
                life.error = nil
            } label: {
                Image(systemName: "xmark")
                    .hkFont(11, .semibold)
                    .foregroundStyle(palette.inkMuted)
                    .frame(width: 36, height: 36)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("关闭错误提示")
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 9)
        .background(palette.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .strokeBorder(palette.coral.opacity(0.32), lineWidth: 0.75)
        )
    }

    // MARK: - 连续消息流（智能滚底，绝不打断翻历史）

    private var messageStream: some View {
        var latest = [String: Int]()
        for msg in life.messages {
            for item in msg.pageSlugs { latest[item.slug] = msg.id }
        }
        let latestBySlug = latest
        return ScrollViewReader { proxy in
            ScrollView(showsIndicators: false) {
                LazyVStack(alignment: .leading, spacing: 12) {
                    if let her = life.her, !her.online, !her.line.isEmpty {
                        noticeLine(her.line, color: palette.inkMuted)
                    }

                    if life.hasMoreMessages {
                        HStack {
                            Spacer()
                            Button {
                                let anchorID = life.messages.first?.id
                                pinnedToBottom = false
                                Task {
                                    await life.loadOlderMessages()
                                    if let anchorID {
                                        proxy.scrollTo("m-\(anchorID)", anchor: .top)
                                    }
                                }
                            } label: {
                                HStack(spacing: 6) {
                                    if life.loadingOlderMessages {
                                        ProgressView().controlSize(.small).tint(palette.inkMuted)
                                    }
                                    Text(life.loadingOlderMessages ? "正在加载…" : "查看更早的对话")
                                        .hkFont(12.5, .medium)
                                        .foregroundStyle(palette.inkMuted)
                                        .spaceTextHalo()
                                }
                                .padding(.horizontal, 12)
                                .frame(minHeight: 30)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .disabled(life.loadingOlderMessages)
                            Spacer()
                        }
                    }

                    if life.messages.isEmpty && !life.isCurrentThreadRunning {
                        emptyConversationStage
                    }

                    ForEach(Array(life.messages.enumerated()), id: \.element.id) { idx, msg in
                        let prevDay = idx > 0 ? life.messages[idx - 1].dayKey : nil
                        if let day = msg.dayKey, day != prevDay {
                            dayDivider(day, time: msg.timeLabel)
                        }
                        ChatMessageRow(message: msg, inlineSlugs: Set(msg.pageSlugs.map(\.slug).filter { latestBySlug[$0] == msg.id }))
                            .id("m-\(msg.id)")
                            .transition(msg.id < 0 && msg.role == "user" && !reduceMotion
                                ? .asymmetric(insertion: .offset(y: 16).combined(with: .opacity), removal: .identity)
                                : .identity)
                    }

                    if let live = life.liveTurn, live.threadID == life.currentThread?.id || live.threadID == 0 {
                        LiveTurnView(live: live)
                            .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { old, height in
                                guard old != height, life.selectedTab == .chat else { return }
                                if pinnedToBottom && !userScrolling {
                                    withAnimation(reduceMotion ? nil : HakoniwaTheme.follow) {
                                        proxy.scrollTo("bottom-anchor", anchor: .bottom)
                                    }
                                } else if !pinnedToBottom {
                                    hasUnseenBelow = true
                                }
                            }
                            .id("live-anchor")
                            .transition(.opacity)
                    } else if !life.running, let tid = life.currentThread?.id, life.pendingFollowupThreadID == tid {
                        HStack(spacing: 7) {
                            ProgressView()
                                .controlSize(.mini)
                                .tint(palette.inkMuted)
                            Text("正在后台查实，稍后自动发回…")
                                .hkFont(13, .medium)
                                .foregroundStyle(palette.inkMuted)
                                .spaceTextHalo()
                        }
                        .padding(.horizontal, 4)
                        .padding(.vertical, 4)
                        .transition(.opacity)
                    }

                    Color.clear
                        .frame(height: 1)
                        .id("bottom-anchor")
                }
                .animation(reduceMotion || userScrolling || !pinnedToBottom ? nil : HakoniwaTheme.snappy,
                           value: life.messages.last.flatMap { $0.id < 0 ? $0.id : nil })
                .padding(.horizontal, 16)
                .padding(.top, 8)
                .padding(.bottom, 10)
            }
            .defaultScrollAnchor(.bottom)
            .scrollBounceBehavior(.always)
            .scrollDismissesKeyboard(.interactively)
            .hkScrollEdgeSoft(.vertical)
            .safeAreaInset(edge: .top, spacing: 0) {
                if !life.isInMainThread {
                    backToMainThreadStrip
                }
            }
            .contentShape(Rectangle())
            .onTapGesture {
                hkDismissKeyboard()
            }
            .onScrollPhaseChange { _, newPhase in
                userScrolling = newPhase == .tracking || newPhase == .interacting || newPhase == .decelerating
            }
            .onScrollGeometryChange(for: ScrollBottomMetrics.self) { geo in
                let contentH = geo.contentSize.height
                let visibleH = geo.visibleRect.height
                let atBottom = contentH <= visibleH + 12 || geo.visibleRect.maxY >= contentH - 48
                let farFromBottom = contentH > visibleH + 160 && (contentH - geo.visibleRect.maxY) > 220
                return ScrollBottomMetrics(atBottom: atBottom, farFromBottom: farFromBottom)
            } action: { _, metrics in
                // 仅在用户手指主动拖拽/惯性滑动时才允许脱离贴底；键盘安全区动画或输入框变高绝不误判为离开底部
                if userScrolling || metrics.atBottom {
                    pinnedToBottom = metrics.atBottom
                }
                if metrics.atBottom {
                    showJumpToBottom = false
                    hasUnseenBelow = false
                } else if metrics.farFromBottom && !pinnedToBottom {
                    showJumpToBottom = true
                } else if !metrics.farFromBottom {
                    showJumpToBottom = false
                }
            }
            .overlay(alignment: .bottom) {
                if showJumpToBottom {
                    Button {
                        HibiHaptics.light()
                        pinnedToBottom = true
                        showJumpToBottom = false
                        hasUnseenBelow = false
                        scrollToBottom(proxy, animated: !reduceMotion)
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "arrow.down")
                                .font(.system(size: 13.5, weight: .semibold))
                            if hasUnseenBelow {
                                Circle()
                                    .fill(palette.accent)
                                    .frame(width: 6, height: 6)
                                Text("新回复")
                                    .hkFont(12.5, .semibold, maxScale: 1.35)
                            }
                        }
                        .foregroundStyle(palette.inkPrimary)
                        .padding(.horizontal, hasUnseenBelow ? 12 : 0)
                        .frame(minWidth: 36, minHeight: 36)
                        .spaceFloatingCapsule(prominence: 0.65, interactive: true)
                        .frame(minWidth: 44, minHeight: 44)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(HakoniwaPressStyle(scale: 0.92))
                    .accessibilityLabel(hasUnseenBelow ? "有新回复，回到底部" : "回到底部")
                    .padding(.bottom, 6)
                    .transition(reduceMotion ? .opacity : .opacity.combined(with: .scale(scale: 0.88)))
                }
            }
            .animation(reduceMotion ? nil : .easeOut(duration: 0.14), value: showJumpToBottom)
            .onChange(of: life.sentTick) { _, _ in
                pinnedToBottom = true
                showJumpToBottom = false
                hasUnseenBelow = false
                scrollToBottom(proxy, animated: !reduceMotion)
            }
            .onChange(of: life.messages.last?.id) { _, _ in
                if pinnedToBottom && !userScrolling && !life.loadingOlderMessages {
                    scrollToBottom(proxy, animated: !reduceMotion)
                } else if !pinnedToBottom && !life.loadingOlderMessages {
                    hasUnseenBelow = true
                }
            }
            .onChange(of: life.liveTurn?.assistantID) { _, _ in
                if life.selectedTab == .chat && pinnedToBottom && !userScrolling {
                    scrollToBottom(proxy, animated: !reduceMotion)
                }
            }
            .onChange(of: life.tabReselectTick) { _, _ in
                guard life.selectedTab == .chat else { return }
                pinnedToBottom = true
                showJumpToBottom = false
                hasUnseenBelow = false
                scrollToBottom(proxy, animated: !reduceMotion)
            }
            .onChange(of: life.currentThread?.id) { _, _ in
                pinnedToBottom = true
                showJumpToBottom = false
                hasUnseenBelow = false
                scrollToBottom(proxy, animated: false)
            }
        }
    }

    private var backToMainThreadStrip: some View {
        HStack {
            Spacer()
            Button {
                HibiHaptics.light()
                Task { await life.openMainThread() }
            } label: {
                HStack(spacing: 4) {
                    Image(systemName: "arrow.uturn.left")
                        .font(.system(size: 11, weight: .semibold))
                    Text("回到主对话")
                        .hkFont(12.5, .medium)
                }
                .foregroundStyle(palette.inkSecondary)
                .padding(.horizontal, 12)
                .padding(.vertical, 6)
                .spaceFloatingCapsule(prominence: 0.65, interactive: true)
            }
            .buttonStyle(HakoniwaPressStyle())
            Spacer()
        }
        .padding(.top, 2)
        .padding(.bottom, 6)
    }

    private var emptyConversationStage: some View {
        VStack(alignment: .leading, spacing: 12) {
            if !palette.isWallpaper {
                HakoniwaMark(size: 32, accent: palette.accent)
                    .padding(.bottom, 2)
            }
            if let note = life.visibleReasonNote {
                Text(note)
                    .hkFont(18, .medium)
                    .foregroundStyle(palette.inkPrimary)
                    .spaceTextHalo()
            } else {
                Text(life.isInMainThread ? "有什么事，直接说就行。" : "新话题准备好了，直接开口。")
                    .hkFont(16.5)
                    .foregroundStyle(palette.inkMuted)
                    .spaceTextHalo()
            }
            if life.nextSchedule != nil {
                let snapshot = life.deskWidgetSnapshot
                TimelineView(.explicit(snapshot.scheduleChangeDates(from: .now))) { context in
                    EmptyChatSchedule(snapshot: snapshot, date: context.date)
                }
            }
        }
        .padding(.vertical, 28)
        .spaceReadingCloud(palette.isWallpaper ? life.wallpaperLook.veilStrength * 0.8 : 0)
    }

    private func dayDivider(_ dayKey: String, time: String? = nil) -> some View {
        HStack(spacing: 12) {
            Spacer()
            let label = [formatDayLabel(dayKey), time].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " ")
            Text(label)
                .hkFont(12, .medium)
                .foregroundStyle(palette.inkMuted)
                .spaceTextHalo()
            Spacer()
        }
        .padding(.top, 8)
        .padding(.bottom, 4)
    }

    private func formatDayLabel(_ dayKey: String) -> String {
        let today = HakoniwaModel.todayDateString()
        if dayKey == today { return "今天" }
        if let yesterday = Calendar.current.date(byAdding: .day, value: -1, to: Date()),
           dayKey == HakoniwaModel.todayDateString(from: yesterday) {
            return "昨天"
        }
        return dayKey
    }

    private func scrollToBottom(_ proxy: ScrollViewProxy, animated: Bool = true) {
        let target = "bottom-anchor"
        if animated && !userScrolling {
            withAnimation(HakoniwaTheme.snappy) {
                proxy.scrollTo(target, anchor: .bottom)
            }
        } else {
            proxy.scrollTo(target, anchor: .bottom)
        }
    }
}

// MARK: - 单条消息渲染（含壁纸浮字暗纱、块级 Markdown、goto/secret/file/widget/opItems、长按反馈菜单）

private struct ChatMessageRow: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    let message: ChatMessage
    let inlineSlugs: Set<String>

    @State private var showSteps = false
    @State private var showThinking = false
    @State private var showTextSelector = false
    @State private var secretValues: [String: String] = [:]

    private var cloudStrength: Double {
        palette.isWallpaper ? max(0.32, life.wallpaperLook.veilStrength) : 0
    }

    var body: some View {
        Group {
            if message.role == "user" {
                userRow
            } else {
                assistantRow
            }
        }
        .sheet(isPresented: $showTextSelector) {
            MessageTextSelectionSheet(text: message.plainText)
                .environment(\.hkPalette, palette)
        }
    }

    private var userRow: some View {
        VStack(alignment: .trailing, spacing: 6) {
            ForEach(message.mediaAttachments) { media in
                HakoniwaMessageAttachmentView(attachment: media)
            }
            if !message.plainText.isEmpty {
                if palette.isWallpaper {
                    // 壁纸态严格遵循 ref：去掉深色气泡卡片，淡金浮字 + 四边化开暗纱
                    Text(message.plainText)
                        .hkFont(15.5, .medium)
                        .foregroundStyle(palette.wallpaperUserInk)
                        .spaceTextHalo()
                        .padding(.horizontal, 4)
                        .padding(.vertical, 4)
                        .spaceReadingCloud(cloudStrength * 0.85)
                } else {
                    Text(message.plainText)
                        .hkFont(15.5)
                        .foregroundStyle(palette.userBubbleInk)
                        .padding(.horizontal, 15)
                        .padding(.vertical, 10)
                        .background(palette.userBubble, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .trailing)
        .padding(.leading, 48)
        .contextMenu {
            if !message.plainText.isEmpty {
                Button {
                    UIPasteboard.general.string = message.plainText
                    life.showNotice("已复制")
                } label: {
                    Label("复制", systemImage: "doc.on.doc")
                }
                Button {
                    showTextSelector = true
                } label: {
                    Label("选择文字 / 识别单号", systemImage: "selection.pin.in.out")
                }
                Button {
                    life.draft = message.plainText
                } label: {
                    Label("填回输入框改写", systemImage: "pencil")
                }
                if life.owner {
                    Button {
                        HibiHaptics.light()
                        life.presentT3QuickCompose(initialPrompt: message.plainText)
                    } label: {
                        Label("转到工坊开写", systemImage: "terminal")
                    }
                }
            }
        }
    }

    private var assistantRow: some View {
        let interactions = ChatMarkdown.interactions(message.plainText, matching: inlineSlugs)
        let mounted = Set(interactions.values.map(\.slug))
        return VStack(alignment: .leading, spacing: 8) {
            if let target = message.originalRequestID {
                ChatOriginalRequest(receipt: message).id(target)
            }

            // 默认彻底隐藏工具步骤与思考过程，仅在用户从长按菜单点开时展现（1:1 Muse 无 AI 工具感）
            if showSteps, !message.toolSteps.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    ForEach(Array(message.toolSteps.enumerated()), id: \.offset) { _, step in
                        Text("· \(step.label)")
                            .hkFont(12.5)
                            .foregroundStyle(palette.inkMuted)
                            .spaceTextHalo()
                    }
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            }

            if showThinking, let thinking = message.thinkingText {
                Text(thinking)
                    .hkFont(13)
                    .foregroundStyle(palette.inkMuted)
                    .padding(.leading, 10)
                    .overlay(alignment: .leading) {
                        Rectangle().fill(palette.divider).frame(width: 2)
                    }
            }

            ForEach(Array(message.steers.enumerated()), id: \.offset) { _, steer in
                Text("补充：\(steer)")
                    .hkFont(13, .medium)
                    .foregroundStyle(palette.accentText)
                    .spaceTextHalo()
            }

            ForEach(message.mediaAttachments) { media in
                HakoniwaMessageAttachmentView(attachment: media)
            }

            if !message.plainText.isEmpty {
                if palette.isWallpaper {
                    ChatMarkdownView(
                        text: message.plainText,
                        textColor: message.status == "failed" ? palette.coral : palette.inkPrimary,
                        interactions: interactions
                    )
                    .spaceTextHalo()
                } else {
                    ChatMarkdownView(
                        text: message.plainText,
                        textColor: message.status == "failed" ? palette.coral : palette.inkPrimary,
                        interactions: interactions
                    )
                    .padding(.horizontal, 15)
                    .padding(.vertical, 11)
                    .background(
                        palette.assistantBubble,
                        in: RoundedRectangle(cornerRadius: 20, style: .continuous)
                    )
                }
            }

            ForEach(message.placeMaps) { map in
                ChatPlaceMap(card: map)
            }

            // goto / mention 深链空间胶囊（原地拉起半屏/大卡片抽屉查看，下拉即回当前对话，绝不生硬跳新页丢上下文）
            ForEach(Array(message.gotoTargets.enumerated()), id: \.offset) { _, link in
                Button {
                    HibiHaptics.light()
                    hkDismissKeyboard()
                    if let workshop = link.workshop {
                        life.openT3Thread(workshop)
                    } else {
                        life.openSpacePeekFromChat(link.target)
                    }
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: "arrow.up.right.square")
                            .hkFont(13, .medium)
                        Text("去「\(link.label)」看看")
                            .hkFont(13.5, .medium)
                        Image(systemName: "chevron.right")
                            .hkFont(10.5, .semibold)
                    }
                    .foregroundStyle(palette.inkPrimary)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                    .spaceFloatingCapsule(prominence: 0.48)
                }
                .buttonStyle(.plain)
            }

            // 对话内嵌：她直接办好的事（支持撤销）
            if !message.opItems.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    ForEach(message.opItems) { op in
                        HStack(spacing: 8) {
                            Image(systemName: op.state == "undone" ? "arrow.uturn.backward" : "checkmark.circle.fill")
                                .hkFont(13)
                                .foregroundStyle(op.state == "undone" ? palette.inkMuted : palette.mint)
                            Text(op.title)
                                .hkFont(13.5, .medium)
                                .foregroundStyle(op.state == "undone" ? palette.inkMuted : palette.inkPrimary)
                                .strikethrough(op.state == "undone")
                                .spaceTextHalo()
                            Spacer(minLength: 4)
                            if op.state == "done", op.canUndo == true {
                                Button("撤销") {
                                    HibiHaptics.light()
                                    Task { await life.undoButlerItem(op.id) }
                                }
                                .hkFont(12.5, .medium)
                                .foregroundStyle(palette.inkSecondary)
                                .padding(.horizontal, 8)
                                .frame(minHeight: 44)
                                .contentShape(Rectangle())
                                .buttonStyle(.plain)
                                .padding(.vertical, -8)
                            }
                        }
                        .padding(.horizontal, 12)
                        .spaceReadingCloud(palette.isWallpaper ? 0.5 : 0)
                    }
                }
            }

            // 对话内嵌：自留地作品卡
            ForEach(message.pageSlugs.filter { !mounted.contains($0.slug) }, id: \.slug) { item in
                if inlineSlugs.contains(item.slug) {
                    ChatInlineKit(slug: item.slug)
                }
                Button {
                    life.activeSanctuarySlug = item.slug
                } label: {
                    HStack(spacing: 10) {
                        Image(systemName: "sparkles.rectangle.stack")
                            .hkFont(15, .semibold)
                            .foregroundStyle(palette.accentText)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.title)
                                .hkFont(14.5, .semibold)
                                .foregroundStyle(palette.inkPrimary)
                            Text("点开把玩")
                                .hkFont(12)
                                .foregroundStyle(palette.inkMuted)
                        }
                        Spacer()
                        Image(systemName: "chevron.right")
                            .hkFont(12, .semibold)
                            .foregroundStyle(palette.inkMuted)
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 11)
                    .background(palette.surface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 16, style: .continuous)
                            .strokeBorder(palette.divider, lineWidth: 0.7)
                    )
                }
                .buttonStyle(.plain)
            }

            // 对话内嵌：安全密钥直存卡 (secret_request)
            ForEach(Array(message.secretRequests.enumerated()), id: \.offset) { _, req in
                secretRequestCard(req)
            }

            // 对话内嵌：交互选项/拍板卡（widget）
            ForEach(Array(message.widgets.enumerated()), id: \.offset) { _, widget in
                inlineWidgetCard(widget)
            }

            // 仅在出错时显式给出重试按钮，正常对话不挂时间戳与重答按钮
            if message.status == "failed" {
                Button {
                    HibiHaptics.light()
                    Task { await life.regenerateMessage(message.id) }
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "arrow.clockwise")
                            .hkFont(11, .semibold)
                        Text("重试")
                            .hkFont(12.5, .medium)
                    }
                    .foregroundStyle(palette.coral)
                    .padding(.horizontal, 6)
                    .frame(minHeight: 44)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(life.running)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.trailing, palette.isWallpaper ? 8 : 34)
        .spaceReadingCloud(cloudStrength)
        .contextMenu {
            if !message.plainText.isEmpty {
                Button {
                    UIPasteboard.general.string = message.plainText
                    life.showNotice("已复制全文")
                } label: {
                    Label("复制全文", systemImage: "doc.on.doc")
                }
                Button {
                    showTextSelector = true
                } label: {
                    Label("选择文字 / 识别单号", systemImage: "selection.pin.in.out")
                }
                if life.owner {
                    Button {
                        HibiHaptics.light()
                        life.presentT3QuickCompose(initialPrompt: message.plainText)
                    } label: {
                        Label("转到工坊开写", systemImage: "terminal")
                    }
                }
            }
            if !message.toolSteps.isEmpty {
                Button {
                    withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) { showSteps.toggle() }
                } label: {
                    Label(showSteps ? "收起执行步骤" : "查看执行步骤", systemImage: "list.bullet")
                }
            }
            if message.thinkingText != nil {
                Button {
                    withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) { showThinking.toggle() }
                } label: {
                    Label(showThinking ? "收起思考过程" : "查看思考过程", systemImage: "brain")
                }
            }
            if life.owner {
                Button {
                    let next = message.mark == "got" ? "" : "got"
                    Task { await life.markMessage(message.id, verdict: next) }
                } label: {
                    Label(message.mark == "got" ? "取消「懂我」" : "懂我", systemImage: message.mark == "got" ? "hand.thumbsup.fill" : "hand.thumbsup")
                }
                Button {
                    let next = message.mark == "missed" ? "" : "missed"
                    Task { await life.markMessage(message.id, verdict: next) }
                } label: {
                    Label(message.mark == "missed" ? "取消「这次没懂」" : "这次没懂", systemImage: message.mark == "missed" ? "hand.thumbsdown.fill" : "hand.thumbsdown")
                }
                Button {
                    let next = message.mark == "dont" ? "" : "dont"
                    Task { await life.markMessage(message.id, verdict: next) }
                } label: {
                    Label(message.mark == "dont" ? "取消「以后别发这种」" : "以后别发这种", systemImage: message.mark == "dont" ? "bell.slash.fill" : "bell.slash")
                }
                if !life.running {
                    Button {
                        Task { await life.regenerateMessage(message.id) }
                    } label: {
                        Label("重新回答", systemImage: "arrow.clockwise")
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func secretRequestCard(_ req: ChatPart) -> some View {
        let secretID = req.id ?? req.key ?? ""
        let keyName = secretID.isEmpty ? "secret" : secretID
        let isSubmitted = (req.state ?? "open") != "open"
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Image(systemName: "lock.shield")
                    .hkFont(13.5, .semibold)
                    .foregroundStyle(palette.accentText)
                Text(req.label ?? req.prompt ?? "安全填入凭据")
                    .hkFont(14.5, .semibold)
                    .foregroundStyle(palette.inkPrimary)
            }
            if let hint = req.hint ?? req.helpText, !hint.isEmpty {
                Text(hint)
                    .hkFont(12.5)
                    .foregroundStyle(palette.inkMuted)
            }
            if isSubmitted {
                Text("已加密保存")
                    .hkFont(13, .medium)
                    .foregroundStyle(palette.mint)
            } else {
                HStack(spacing: 8) {
                    SecureField(
                        "粘贴密钥（加密直存，不进聊天记录）",
                        text: Binding(
                            get: { secretValues[keyName] ?? "" },
                            set: { secretValues[keyName] = $0 }
                        )
                    )
                    .hkFont(14)
                    .foregroundStyle(palette.inkPrimary)
                    .padding(.horizontal, 12)
                    .frame(minHeight: 38)
                    .background(palette.canvas, in: RoundedRectangle(cornerRadius: 10, style: .continuous))

                    SpaceActionPill(label: "存入", style: .primary) {
                        let val = secretValues[keyName] ?? ""
                        Task {
                            let accepted = await life.submitChatSecret(messageID: message.id, secretID: secretID, value: val)
                            if accepted {
                                secretValues[keyName] = ""
                            }
                        }
                    }
                }
            }
        }
        .padding(12)
        .background(palette.surface, in: RoundedRectangle(cornerRadius: 22, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 22, style: .continuous)
                .strokeBorder(palette.divider, lineWidth: 0.75)
        )
    }

    @ViewBuilder
    private func inlineWidgetCard(_ widget: ChatPart) -> some View {
        let wid = widget.id ?? ""
        let isOpen = (widget.state ?? "open") == "open"
        VStack(alignment: .leading, spacing: 10) {
            if let prompt = widget.prompt, !prompt.isEmpty {
                Text(prompt)
                    .hkFont(15, .semibold)
                    .foregroundStyle(palette.inkPrimary)
                    .spaceTextHalo()
            }
            if let help = widget.helpText, !help.isEmpty {
                Text(help)
                    .hkFont(13)
                    .foregroundStyle(palette.inkMuted)
                    .spaceTextHalo()
            }
            if isOpen {
                if life.submittingWidgetID == "\(message.id):\(wid)" {
                    HStack(spacing: 6) {
                        if life.running {
                            ProgressView()
                                .controlSize(.mini)
                        }
                        Text(life.running ? "正在提交…" : "请刷新对话核对提交结果")
                            .hkFont(13, .medium)
                            .foregroundStyle(palette.inkMuted)
                    }
                } else {
                    ChatQuestionButton(card: widget, disabled: life.running || !life.owner) { body in
                        life.submitChatWidget(messageID: message.id, widgetID: wid, body: body)
                    }
                }
            } else if widget.state == "submitting" || widget.state == "dispatching" {
                Text("正在提交给工坊…")
                    .hkFont(13, .medium)
                    .foregroundStyle(palette.inkMuted)
            } else if widget.state == "unknown" {
                VStack(alignment: .leading, spacing: 8) {
                    Text(widget.deliveryDetail?.isEmpty == false ? (widget.deliveryDetail ?? "") : "投递结果待核对（请勿重复提交）")
                        .hkFont(13, .medium)
                        .foregroundStyle(palette.inkMuted)
                    if let threadId = widget.t3Target?.threadId, !threadId.isEmpty, life.owner {
                        let busy = life.submittingWidgetID == "\(message.id):\(wid)"
                        Button(busy ? "核对中…" : "重新核对状态") {
                            Task {
                                await life.performChatWidgetAction(messageID: message.id, widgetID: wid, reconcile: true)
                            }
                        }
                        .font(.subheadline.weight(.medium))
                        .disabled(life.running || busy)
                    }
                }
            } else if widget.state == "dismissed" {
                HStack(spacing: 10) {
                    Text(widget.discussed == true ? "已转文字聊" : "已略过")
                        .hkFont(13, .medium)
                        .foregroundStyle(palette.inkMuted)
                    if widget.discussed == true,
                       widget.reopenable != false,
                       let threadId = widget.t3Target?.threadId,
                       !threadId.isEmpty,
                       life.owner {
                        let busy = life.submittingWidgetID == "\(message.id):\(wid)"
                        Button(busy ? "展开中…" : "重新展开选择") {
                            Task {
                                await life.performChatWidgetAction(messageID: message.id, widgetID: wid, reopen: true)
                            }
                        }
                        .font(.subheadline.weight(.medium))
                        .disabled(life.running || busy)
                    }
                }
            } else if let chosen = widget.chosen, !chosen.isEmpty {
                HStack(spacing: 5) {
                    Image(systemName: "checkmark")
                        .hkFont(11, .bold)
                        .foregroundStyle(palette.mint)
                    Text("已选：\(chosen)")
                        .hkFont(13, .medium)
                        .foregroundStyle(palette.inkMuted)
                }
            }
        }
        .padding(palette.isWallpaper ? 12 : 14)
        .background(palette.surface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .spaceReadingCloud(palette.isWallpaper ? 0.52 : 0)
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(palette.divider, lineWidth: 0.75)
        )
    }
}

private struct LiveTurnView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    let live: ChatLiveState

    var body: some View {
        let hasText = !live.text.isEmpty
        VStack(alignment: .leading, spacing: 8) {
            if !live.steps.isEmpty {
                Text(live.steps.map(\.label).suffix(3).joined(separator: " · "))
                    .hkFont(12.5, .medium)
                    .foregroundStyle(palette.inkMuted)
                    .spaceTextHalo()
                    .contentTransition(.opacity)
            }
            if !live.said.isEmpty && !hasText {
                Text(live.said)
                    .hkFont(15.5, .medium)
                    .foregroundStyle(palette.inkPrimary)
                    .spaceTextHalo()
            }
            if !live.thinking.isEmpty, !hasText {
                Text(live.thinking)
                    .hkFont(13)
                    .foregroundStyle(palette.inkMuted)
                    .lineLimit(4)
                    .padding(.leading, 10)
                    .overlay(alignment: .leading) {
                        Rectangle().fill(palette.divider).frame(width: 2)
                    }
            }
            ForEach(Array(live.steers.enumerated()), id: \.offset) { _, s in
                Text("补充：\(s)")
                    .hkFont(13, .medium)
                    .foregroundStyle(palette.accentText)
                    .spaceTextHalo()
            }
            if !hasText {
                HStack(spacing: 8) {
                    ThinkingDotsIndicator(tint: palette.accentText)
                    if !live.status.isEmpty {
                        Text(live.status)
                            .hkFont(14, .medium)
                            .foregroundStyle(palette.inkSecondary)
                            .contentTransition(.opacity)
                            .spaceTextHalo()
                    }
                }
                .padding(.horizontal, palette.isWallpaper ? 4 : 14)
                .padding(.vertical, palette.isWallpaper ? 4 : 10)
                .background(
                    palette.isWallpaper ? Color.clear : palette.assistantBubble,
                    in: RoundedRectangle(cornerRadius: 20, style: .continuous)
                )
            } else {
                if palette.isWallpaper {
                    ChatMarkdownView(text: live.text, isStreaming: true)
                        .spaceTextHalo()
                } else {
                    ChatMarkdownView(text: live.text, isStreaming: true)
                        .padding(.horizontal, 15)
                        .padding(.vertical, 11)
                        .background(
                            palette.assistantBubble,
                            in: RoundedRectangle(cornerRadius: 20, style: .continuous)
                        )
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.trailing, palette.isWallpaper ? 8 : 34)
        .spaceReadingCloud(palette.isWallpaper ? max(0.30, life.wallpaperLook.veilStrength) : 0)
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.16), value: hasText)
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.16), value: live.status)
    }
}

/// 轻盈克制的三点呼吸等待态（替代生硬微型菊花，支持减弱动态效果）。
private struct ThinkingDotsIndicator: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    let tint: Color
    @State private var phase = 0

    var body: some View {
        HStack(spacing: 4) {
            ForEach(0..<3, id: \.self) { idx in
                Circle()
                    .fill(tint)
                    .frame(width: 6, height: 6)
                    .scaleEffect(!reduceMotion && phase == idx ? 1.25 : 0.85)
                    .opacity(reduceMotion ? 0.7 : (phase == idx ? 1.0 : 0.36))
            }
        }
        .accessibilityLabel("正在思考")
        .task {
            guard !reduceMotion else { return }
            while !Task.isCancelled {
                try? await Task.sleep(for: .milliseconds(320))
                withAnimation(.easeInOut(duration: 0.26)) {
                    phase = (phase + 1) % 3
                }
            }
        }
    }
}

private struct ChatOriginalRequest: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    let receipt: ChatMessage
    @State private var showing = false
    @State private var content: String?

    var body: some View {
        Button {
            content = nil
            showing = true
        } label: {
            Label("查看原话", systemImage: "arrowshape.turn.up.left")
                .hkFont(13, .medium)
                .foregroundStyle(palette.accentText)
                .spaceTextHalo()
                .frame(minHeight: 44)
        }
        .buttonStyle(.plain)
        .sheet(isPresented: $showing) {
            NavigationStack {
                Group {
                    if let content {
                        ScrollView {
                            Text(verbatim: content)
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding()
                        }
                    } else {
                        ProgressView()
                    }
                }
                .navigationTitle("你的原话")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .confirmationAction) {
                        Button("完成") { showing = false }
                    }
                }
                .task {
                    let text = await life.originalRequestText(for: receipt)
                    guard !Task.isCancelled else { return }
                    content = text ?? "暂时读不到这条原话。"
                }
            }
            .preferredColorScheme(palette.preferredColorScheme)
            .presentationDetents([.medium, .large])
            .presentationDragIndicator(.visible)
        }
    }
}

/// 自由划词复制与链接/快递单号/电话/日期智能直点面板（基于原生 UITextView dataDetectorTypes）。
private struct MessageTextSelectionSheet: View {
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss
    let text: String

    var body: some View {
        NavigationStack {
            SelectableDataDetectorTextView(text: text, isLight: palette.isLight)
                .padding(.horizontal, 14)
                .padding(.top, 8)
                .background(palette.canvas.ignoresSafeArea())
                .navigationTitle("选择文字")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("复制全文") {
                            UIPasteboard.general.string = text
                            HibiHaptics.success()
                            dismiss()
                        }
                    }
                    ToolbarItem(placement: .confirmationAction) {
                        Button("完成") { dismiss() }
                            .fontWeight(.semibold)
                    }
                }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .tint(palette.accent)
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
    }
}

private struct SelectableDataDetectorTextView: UIViewRepresentable {
    let text: String
    let isLight: Bool

    func makeUIView(context: Context) -> UITextView {
        let tv = UITextView()
        tv.isEditable = false
        tv.isSelectable = true
        tv.backgroundColor = .clear
        tv.textContainerInset = UIEdgeInsets(top: 12, left: 4, bottom: 28, right: 4)
        tv.dataDetectorTypes = [.link, .phoneNumber, .shipmentTrackingNumber, .flightNumber, .calendarEvent]
        tv.alwaysBounceVertical = true
        return tv
    }

    func updateUIView(_ tv: UITextView, context: Context) {
        let paragraph = NSMutableParagraphStyle()
        paragraph.lineSpacing = 5
        let ink = isLight
            ? UIColor(red: 0x1A / 255.0, green: 0x19 / 255.0, blue: 0x17 / 255.0, alpha: 1.0)
            : UIColor(red: 1.0, green: 0.992, blue: 0.973, alpha: 1.0)
        let accent = isLight
            ? UIColor(red: 0.72, green: 0.43, blue: 0.08, alpha: 1.0)
            : UIColor(red: 0.93, green: 0.66, blue: 0.30, alpha: 1.0)
        tv.linkTextAttributes = [
            .foregroundColor: accent,
            .underlineStyle: NSUnderlineStyle.single.rawValue,
        ]
        tv.tintColor = accent
        tv.attributedText = NSAttributedString(
            string: text,
            attributes: [
                .font: UIFont.preferredFont(forTextStyle: .body),
                .foregroundColor: ink,
                .paragraphStyle: paragraph,
            ]
        )
    }
}

/// 和台面小组件共用紧凑日程。离线、过期或来源不明时，不把旧标题当作新安排。
struct EmptyChatSchedule: View {
    let snapshot: SharedDeskWidgetSnapshot
    let date: Date
    @Environment(\.hkPalette) private var palette

    var body: some View {
        if let time = snapshot.scheduleTime(at: date), let title = snapshot.nextScheduleTitle {
            HStack(spacing: 8) {
                Text(time)
                    .hkFont(13.5, .semibold, mono: true)
                    .foregroundStyle(palette.inkPrimary)
                Text(title)
                    .hkFont(14, .medium)
                    .foregroundStyle(palette.inkSecondary)
                    .lineLimit(1)
            }
            .spaceTextHalo()
        } else if let note = snapshot.scheduleNote(at: date) {
            Text(note)
                .hkFont(13.5, .medium)
                .foregroundStyle(palette.inkSecondary)
                .spaceTextHalo()
        }
    }
}
