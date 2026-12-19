import AVFoundation
import PhotosUI
import SwiftUI
import UIKit
import UniformTypeIdentifiers

/// 只在原有会话内存草稿中暂存。不复用已提交的编辑缓冲区，也不从回执触发重发。
struct T3ReplyDraft {
    struct Key: Hashable {
        let environment: String
        let thread: String
        let epoch: Int
    }
    struct Entry: Identifiable {
        let id = UUID()
        var text = ""
        var attachments: [T3ThreadDetailView.T3LocalAttachment] = []
        var note = "暂存草稿"
        var isEmpty: Bool { text.isEmpty && attachments.isEmpty }
    }

    var editor = Entry()
    var uploads = 0
    private(set) var saved: [Entry] = []

    mutating func take() -> Entry? {
        guard uploads == 0,
              !editor.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !editor.attachments.isEmpty
        else { return nil }
        defer { editor = Entry() }
        return editor
    }

    mutating func keep(_ previous: Entry, after error: Error) {
        var copy = previous
        if case LifeFailure.http(409, _) = error {
            copy.note = "运行已变化，未发送"
        } else {
            copy.note = "发送未确认，请先核对会话"
        }
        saved.append(copy)
    }

    mutating func keepAnswer(_ text: String, after error: Error? = nil) {
        guard !text.isEmpty else { return }
        let entry = Entry(text: text, note: "旧题答复，未发送")
        if let error { keep(entry, after: error) } else { saved.append(entry) }
    }

    mutating func edit(_ id: UUID) {
        guard uploads == 0, let index = saved.firstIndex(where: { $0.id == id }) else { return }
        let replacement = saved.remove(at: index)
        if !editor.isEmpty { saved.append(editor) }
        editor = replacement
        editor.note = "暂存草稿"
    }

    mutating func discard(_ id: UUID) { saved.removeAll { $0.id == id } }
}

/// 纯原生 T3 会话详情页（NavigationStack 推入，支持左边缘右滑返回秒切会话）：
/// 完整消息不截断 + 折叠式工具/思考步骤 + 流式期间零打断滑动 + 多题问答与审批 + 排队管理 + 图片/视频/文件/语音输入。
struct T3ThreadDetailView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @ObservedObject private var dictation = VoiceDictationEngine.shared

    let target: T3ThreadJumpTarget

    @State private var detail: T3ThreadDetailResponse?
    @State private var cachedTimeline: [T3TimelineItem] = []
    @State private var optimisticMessages: [OptimisticUserMessage] = []
    @State private var optimisticQueued: [T3QueuedMessage] = []
    @State private var pendingStreamDetail: T3ThreadDetailResponse?
    @State private var loadedTargetID: String
    @State private var loading: Bool
    private let seededDetail: Bool
    @State private var errorMessage: String?
    @State private var sendModeWhileLive: LiveSendMode = .steer
    @State private var sending = false
    @State private var acting = false
    @State private var showDiffSheet = false
    @State private var showModelSheet = false
    @State private var showRenameAlert = false
    @State private var renameDraft = ""
    @State private var showPhotosPicker = false
    @State private var pickedPhotoItems: [PhotosPickerItem] = []
    @State private var showFileImporter = false
    @State private var showCamera = false
    @State private var pinnedToBottom = true
    @State private var userScrolling = false
    @State private var showJumpToBottom = false
    @State private var hasUnreadBelow = false
    @State private var forceScrollToken = 0
    @FocusState private var composerFocused: Bool

    struct OptimisticUserMessage: Identifiable, Equatable {
        var id: String
        var text: String
        var attachments: [T3MessageAttachment]
        var createdAt: Date
        var confirmed: Bool = false
    }

    private struct ScrollBottomMetrics: Equatable {
        var atBottom: Bool
        var farFromBottom: Bool
    }

    enum LiveSendMode: String, CaseIterable {
        case steer
        case queue
        var title: String { self == .steer ? "插话" : "排队" }
    }

    struct T3LocalAttachment: Identifiable, Equatable {
        var id: String { uploaded.id }
        var uploaded: T3MessageAttachment
        var thumbnail: UIImage?
        var isVideo: Bool { uploaded.mimeType.hasPrefix("video/") }
        var isImage: Bool { uploaded.mimeType.hasPrefix("image/") || uploaded.type == "image" }
    }

    init(target: T3ThreadJumpTarget, initialDetail: T3ThreadDetailResponse? = nil) {
        self.target = target
        _detail = State(initialValue: initialDetail)
        _loadedTargetID = State(initialValue: target.id)
        _loading = State(initialValue: initialDetail == nil)
        self.seededDetail = (initialDetail != nil)
        if let initialDetail {
            _cachedTimeline = State(initialValue: T3TimelineBuilder.build(
                messages: initialDetail.messages,
                activities: initialDetail.activities,
                isThreadLive: initialDetail.meta.isLive
            ))
        }
    }

    private var meta: T3ThreadSummary? { detail?.meta }
    private var dThreadId: String { detail?.meta.threadId ?? target.threadId }
    private var dEnvId: String {
        let e = detail?.meta.environmentId ?? ""
        return e.isEmpty ? target.environmentId : e
    }
    private var draftKey: T3ReplyDraft.Key {
        .init(environment: dEnvId, thread: target.threadId, epoch: life.authEpoch)
    }
    private var draft: T3ReplyDraft {
        get { life.t3DraftsByThread[draftKey] ?? T3ReplyDraft() }
        nonmutating set { life.t3DraftsByThread[draftKey] = newValue }
    }
    private var replyText: String {
        get { draft.editor.text }
        nonmutating set { draft.editor.text = newValue }
    }
    private var pendingAttachments: [T3LocalAttachment] { draft.editor.attachments }
    private var uploadingAttachment: Bool { draft.uploads > 0 }

    var body: some View {
        Group {
            if loading && detail == nil {
                VStack(spacing: 10) {
                    ProgressView().tint(palette.inkMuted)
                    Text("加载会话内容…")
                        .hkFont(13.5)
                        .foregroundStyle(palette.inkMuted)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let errorMessage, detail == nil {
                VStack(spacing: 14) {
                    Text(errorMessage)
                        .hkFont(14.5)
                        .foregroundStyle(palette.coral)
                        .multilineTextAlignment(.center)
                        .padding(.horizontal, 24)
                    HStack(spacing: 12) {
                        SpaceActionPill(label: "重试", style: .secondary) {
                            Task { await reload(includeDiff: true) }
                        }
                        SpaceActionPill(label: "网页工作台打开", style: .primary) {
                            openFullWorkbench()
                        }
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let d = detail {
                VStack(spacing: 0) {
                    detailScrollContent(d)
                    let queued = effectiveQueuedMessages(d)
                    if !queued.isEmpty {
                        queuedMessagesBar(queued, activeRunId: d.meta.activeRunId)
                    }
                    composerBar(meta: d.meta)
                }
            }
        }
        .background(palette.canvas.ignoresSafeArea())
        .navigationTitle("")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .principal) {
                VStack(alignment: .leading, spacing: 1) {
                    Text(meta?.title ?? (target.title.isEmpty ? "工坊会话" : target.title))
                        .hkFont(15.5, .semibold)
                        .foregroundStyle(palette.inkPrimary)
                        .lineLimit(1)
                    if let m = meta {
                        HStack(spacing: 4) {
                            Text(m.project)
                            Text("·")
                            Text(m.deviceShortLabel)
                        }
                        .hkFont(11.5, .medium)
                        .foregroundStyle(palette.inkMuted)
                        .lineLimit(1)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }

            ToolbarItemGroup(placement: .topBarTrailing) {
                if let git = detail?.git, git.hasAnySummary {
                    Button {
                        HibiHaptics.light()
                        showDiffSheet = true
                    } label: {
                        Image(systemName: "doc.text.magnifyingglass")
                            .font(.system(size: 15, weight: .medium))
                    }
                    .accessibilityLabel("查看代码改动 Diff（\(git.effectiveFileCount) 个文件）")
                }

                Menu {
                    if let m = meta, !m.branch.isEmpty {
                        Section("分支：\(m.branch)") {}
                    }
                    if let pr = meta?.pullRequests.first, let num = pr.number, let url = URL(string: pr.url) {
                        Link(destination: url) {
                            Label("打开 PR #\(num)", systemImage: "arrow.triangle.pull")
                        }
                    }

                    Button {
                        Task { await reload(includeDiff: true) }
                    } label: {
                        Label("刷新最新状态", systemImage: "arrow.clockwise")
                    }

                    if let m = meta {
                        Button {
                            let act = m.pinned ? "unpin" : "pin"
                            runAction {
                                try await life.organizeT3Thread(threadId: dThreadId, environmentId: dEnvId, action: act)
                                await reload(silent: true, includeDiff: false)
                            }
                        } label: {
                            Label(m.pinned ? "取消置顶" : "置顶会话", systemImage: m.pinned ? "pin.slash" : "pin")
                        }

                        Button {
                            renameDraft = m.title
                            showRenameAlert = true
                        } label: {
                            Label("重命名", systemImage: "pencil")
                        }

                        if m.isLive {
                            Button(role: .destructive) {
                                runAction {
                                    try await life.interruptT3Thread(threadId: m.threadId, environmentId: m.environmentId.isEmpty ? target.environmentId : m.environmentId, activeRunId: m.activeRunId)
                                    await reload(silent: true, includeDiff: false)
                                }
                            } label: {
                                Label("停止运行", systemImage: "stop.circle")
                            }
                        }

                        Button {
                            let act = m.settled ? "unsettle" : "settle"
                            runAction {
                                try await life.organizeT3Thread(threadId: dThreadId, environmentId: dEnvId, action: act)
                                await reload(silent: true, includeDiff: false)
                            }
                        } label: {
                            Label(m.settled ? "恢复为活跃" : "收尾会话", systemImage: m.settled ? "arrow.uturn.backward.circle" : "checkmark.circle")
                        }

                        Button(role: .destructive) {
                            runAction {
                                try await life.organizeT3Thread(threadId: dThreadId, environmentId: dEnvId, action: "archive")
                                dismiss()
                            }
                        } label: {
                            Label("归档会话", systemImage: "archivebox")
                        }
                    }

                    Divider()

                    Button {
                        openFullWorkbench()
                    } label: {
                        Label("在网页工作台打开（终端/预览）", systemImage: "macwindow")
                    }
                } label: {
                    Image(systemName: "ellipsis.circle")
                }
                .accessibilityLabel("会话更多操作")
            }
        }
        .sheet(isPresented: $showDiffSheet) {
            if let git = detail?.git {
                T3DiffReviewSheet(
                    title: meta?.title ?? "代码改动",
                    threadId: dThreadId,
                    environmentId: dEnvId,
                    runs: detail?.runs ?? [],
                    git: git,
                    onRefresh: { await reload(silent: true, includeDiff: true) }
                )
                .environment(life)
                .environment(\.hkPalette, palette)
            }
        }
        .sheet(isPresented: $showModelSheet) {
            T3ModelConfigSheet(
                environmentId: dEnvId,
                currentProvider: meta?.provider ?? "",
                currentModel: meta?.model ?? "",
                currentOptions: meta?.modelOptions ?? [:]
            ) { prov, model, opts in
                runAction {
                    try await life.configureT3Thread(
                        threadId: dThreadId,
                        environmentId: dEnvId,
                        provider: prov,
                        model: model,
                        modelOptions: opts
                    )
                    await reload(silent: true, includeDiff: false)
                }
            }
            .environment(life)
            .environment(\.hkPalette, palette)
        }
        .sheet(isPresented: $showCamera) {
            CameraCaptureSheet { image in
                if let data = image.jpegData(compressionQuality: 0.85) {
                    upload { key in await uploadImageAttachment(key, data: data, image: image, name: "camera.jpg", mimeType: "image/jpeg") }
                }
            }
            .ignoresSafeArea()
        }
        .photosPicker(isPresented: $showPhotosPicker, selection: $pickedPhotoItems, maxSelectionCount: 4, matching: .any(of: [.images, .videos]))
        .fileImporter(
            isPresented: $showFileImporter,
            allowedContentTypes: [.movie, .image, .pdf, .plainText, .json, .data],
            allowsMultipleSelection: false
        ) { result in
            if case let .success(urls) = result, let first = urls.first {
                upload { key in await uploadPickedFile(key, url: first) }
            }
        }
        .onChange(of: pickedPhotoItems) { _, items in
            guard !items.isEmpty else { return }
            let batch = items
            pickedPhotoItems = []
            upload { key in
                for item in batch {
                    if item.supportedContentTypes.contains(where: { $0.conforms(to: .movie) }),
                       let movie = try? await item.loadTransferable(type: PickedMovieTransferable.self) {
                        await uploadPickedVideo(key, url: movie.url)
                        try? FileManager.default.removeItem(at: movie.url)
                    } else if let data = try? await item.loadTransferable(type: Data.self) {
                        let img = UIImage(data: data)
                        let jpeg = img?.jpegData(compressionQuality: 0.85) ?? data
                        await uploadImageAttachment(key, data: jpeg, image: img, name: "photo.jpg", mimeType: "image/jpeg")
                    }
                }
            }
        }
        .alert("重命名会话", isPresented: $showRenameAlert) {
            TextField("新标题", text: $renameDraft)
            Button("取消", role: .cancel) {}
            Button("保存") {
                let clean = renameDraft.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !clean.isEmpty else { return }
                runAction {
                    try await life.organizeT3Thread(threadId: dThreadId, environmentId: dEnvId, action: "rename", value: clean)
                    await reload(silent: true, includeDiff: false)
                }
            }
        }
        .onAppear {
            if detail == nil, !seededDetail,
               let cached = life.cachedT3ThreadDetail(threadId: target.threadId, environmentId: target.environmentId) {
                applyDetail(cached)
                loading = false
            }
        }
        .onDisappear {
            if dictation.isListening { _ = dictation.stopListening() }
        }
        .task(id: "\(target.id)|\(life.owner)") {
            guard !seededDetail else { return }
            if loadedTargetID != target.id {
                loadedTargetID = target.id
                detail = nil
                cachedTimeline = []
                optimisticMessages = []
                optimisticQueued = []
                pendingStreamDetail = nil
                errorMessage = nil
                loading = true
            }
            if detail == nil,
               let cached = life.cachedT3ThreadDetail(threadId: target.threadId, environmentId: target.environmentId) {
                applyDetail(cached)
                loading = false
            }
            // 冷启动点推送直达时等待 owner 鉴权就绪再首拉，避免未登录瞬间先撞报错空屏
            guard life.owner else {
                if detail == nil {
                    loading = true
                    errorMessage = nil
                }
                return
            }
            // 首屏绝不等重型 git diff RPC，先毫秒级拉消息与状态上屏，Diff 异步后台补齐
            await reload(silent: detail != nil, includeDiff: false)
            Task { await reload(silent: true, includeDiff: true) }
            // 优先使用服务端高响应 SSE 流平滑更新；手指拖拽或惯性滑动期间暂存帧、松手停稳后再落屏
            var wasLive = detail?.meta.isLive ?? false
            var lastRunCount = detail?.runs.count ?? 0
            while !Task.isCancelled {
                do {
                    for try await streamed in life.streamT3ThreadDetail(threadId: dThreadId, environmentId: dEnvId) {
                        guard !Task.isCancelled else { break }
                        guard let merged = streamed.forThreadDisplay(over: pendingStreamDetail ?? detail),
                              life.cacheT3ThreadDetail(merged) else { continue }
                        if userScrolling {
                            pendingStreamDetail = merged
                        } else if detail != merged {
                            applyDetail(merged)
                        }
                        errorMessage = nil
                        let nowLive = merged.meta.isLive
                        let nowRunCount = merged.runs.count
                        if (wasLive && !nowLive) || (nowRunCount > lastRunCount && !nowLive) {
                            Task { await reload(silent: true, includeDiff: true) }
                        }
                        wasLive = nowLive
                        lastRunCount = nowRunCount
                    }
                } catch {
                    // SSE 异常断流时静默回退到轻轮询，不打扰用户阅读
                }
                guard !Task.isCancelled else { break }
                let pauseSec: Double = (detail?.meta.isLive == true) ? 1.0 : 4.0
                try? await Task.sleep(for: .seconds(pauseSec))
                guard !Task.isCancelled else { break }
                await reload(silent: true, includeDiff: false)
            }
        }
    }

    // MARK: - 主内容滚动区

    private func detailScrollContent(_ d: T3ThreadDetailResponse) -> some View {
        let key = draftKey
        let timeline = cachedTimeline
        let firstMsgId = d.messages.first?.id ?? ""
        let lastUserMsgId = d.messages.last(where: \.isUser)?.id
        let lastAssistantMsgId = d.messages.last(where: { !$0.isUser })?.id
        let hasLiveStep = timeline.contains {
            if case .liveStep = $0 { return true }
            return false
        }
        let streamSig = "\(d.messages.count):\(d.messages.last?.text.count ?? 0):\(timeline.count):\(optimisticMessages.count):\(d.plans.count):\(d.subagents.count):\(d.activePendingRequest?.requestId ?? ""):\(d.activePendingRequest?.requestVersion ?? ""):\(d.meta.lastError)"

        return ScrollViewReader { proxy in
            ScrollView {
                // 使用确定性布局 VStack + T3EquatableMessageRow.equatable()：
                // 彻底根治流式输出期间 LazyVStack 离屏高度重估引发的白屏闪烁与回弹跳底；
                // ScrollView 位于外层 VStack 中输入栏严格上方，物理上绝不会有任何消息被输入框挡住。
                VStack(alignment: .leading, spacing: 14) {
                    if !d.subagents.isEmpty {
                        T3SubagentsCard(subagents: d.subagents) { sa in
                            guard !sa.threadId.isEmpty else { return }
                            HibiHaptics.light()
                            life.openT3Thread(T3ThreadJumpTarget(
                                threadId: sa.threadId,
                                environmentId: dEnvId,
                                title: sa.title
                            ), push: true)
                        }
                    }

                    if timeline.isEmpty {
                        if d.meta.isLive {
                            T3WorkingTimerRow(startedAt: d.meta.activeRunStartedAt.isEmpty ? d.meta.updatedAt : d.meta.activeRunStartedAt)
                        } else {
                            Text("暂时还没有消息，可以直接在下方发指令。")
                                .hkFont(14.5)
                                .foregroundStyle(palette.inkMuted)
                                .padding(.vertical, 24)
                        }
                    } else {
                        if d.meta.isLive && lastUserMsgId == nil {
                            T3WorkingTimerRow(startedAt: d.meta.activeRunStartedAt.isEmpty ? d.meta.updatedAt : d.meta.activeRunStartedAt)
                        }
                        ForEach(timeline) { item in
                            switch item {
                            case .message(let msg):
                                T3EquatableMessageRow(
                                    msg: msg,
                                    environmentId: dEnvId,
                                    collapsePromptByDefault: msg.isUser && ((d.meta.isDispatch && msg.id == firstMsgId) || msg.text.count > 260),
                                    isAutomatedPrompt: d.meta.isDispatch && msg.id == firstMsgId,
                                    isStreaming: d.meta.isLive && msg.id == lastAssistantMsgId,
                                    onCopy: { text in
                                        UIPasteboard.general.string = text
                                        HibiHaptics.light()
                                        life.showNotice("已复制内容")
                                    },
                                    onQuote: { text in
                                        HibiHaptics.selection()
                                        quoteIntoComposer(text)
                                    },
                                    onOpenImage: { img, title in
                                        HibiHaptics.light()
                                        life.activeLightbox = HakoniwaLightboxItem(image: img, title: title)
                                    }
                                )
                                .equatable()

                                if d.meta.isLive && msg.id == lastUserMsgId {
                                    T3WorkingTimerRow(startedAt: d.meta.activeRunStartedAt.isEmpty ? d.meta.updatedAt : d.meta.activeRunStartedAt)
                                }

                            case .workSummary(_, let summary, let items):
                                T3WorkSummaryRow(summary: summary, items: items)

                            case .reasoningNote(let act):
                                T3ReasoningLine(activity: act)

                            case .liveStep(let act):
                                T3LiveStepRow(activity: act)
                            }
                        }
                    }

                    if let plan = d.latestActionablePlan {
                        T3ProposedPlanCard(
                            plan: plan,
                            awaitingReply: d.activePendingRequest != nil,
                            acting: acting || sending,
                            onImplement: { approveAndImplementPlan(plan, in: d.meta) },
                            onRequestChanges: { quotePlanForRevision(plan) }
                        )
                    }

                    if d.meta.isLive && !hasLiveStep {
                        HStack(spacing: 8) {
                            T3BreathingDot(color: palette.mint)
                            Text("正在思考与整理下一步…")
                                .hkFont(13.5)
                                .foregroundStyle(palette.inkMuted)
                        }
                        .padding(.vertical, 2)
                    }

                    // 审批卡、提问卡与报错条统一紧贴时间线底部锚点上方，进页第一眼即可直接操作
                    if !d.meta.lastError.isEmpty && d.meta.isFailed {
                        errorBanner(d.meta.lastError)
                    }

                    if let errorMessage, !errorMessage.isEmpty {
                        Text(errorMessage)
                            .hkFont(13.5, .medium)
                            .foregroundStyle(palette.coral)
                    }

                    if let pending = d.activePendingRequest {
                        T3PendingRequestView(
                            request: pending,
                            acting: acting,
                            onRespond: { decision, answers in
                                respond(to: pending, key: key, decision: decision, answers: answers)
                            },
                            onSaveDraft: { text in
                                guard life.owner, life.authEpoch == key.epoch else { return }
                                life.t3DraftsByThread[key, default: .init()].keepAnswer(text)
                            },
                            onOpenWorkbench: openFullWorkbench
                        )
                        .id(pending)
                        .id(key)
                    }

                    if !optimisticMessages.isEmpty {
                        ForEach(optimisticMessages) { opt in
                            optimisticUserRow(opt)
                        }
                        if !d.meta.isLive {
                            HStack(spacing: 8) {
                                T3BreathingDot(color: palette.mint)
                                Text(optimisticMessages.last?.confirmed == true ? "已送达，等待回应…" : "正在发送…")
                                    .hkFont(13.5)
                                    .foregroundStyle(palette.inkMuted)
                            }
                            .padding(.vertical, 2)
                        }
                    }

                    Color.clear.frame(height: 10).id("t3-detail-bottom")
                }
                .padding(.horizontal, 18)
                .padding(.top, 12)
                .padding(.bottom, 12)
                .contentShape(Rectangle())
                .onTapGesture {
                    if composerFocused { composerFocused = false }
                }
            }
            .defaultScrollAnchor(.bottom)
            .scrollBounceBehavior(.always)
            .onScrollPhaseChange { _, newPhase in
                let active = newPhase == .tracking || newPhase == .interacting || newPhase == .decelerating
                userScrolling = active
                if !active, let pending = pendingStreamDetail {
                    pendingStreamDetail = nil
                    if detail != pending {
                        applyDetail(pending)
                    }
                }
            }
            .onScrollGeometryChange(for: ScrollBottomMetrics.self) { geo in
                let contentH = geo.contentSize.height
                let visibleH = geo.visibleRect.height
                let remaining = contentH - geo.visibleRect.maxY
                let atBottom = contentH <= visibleH + 12 || remaining <= 36
                let farFromBottom = contentH > visibleH + 120 && remaining > 140
                return ScrollBottomMetrics(atBottom: atBottom, farFromBottom: farFromBottom)
            } action: { _, metrics in
                if userScrolling || metrics.atBottom {
                    pinnedToBottom = metrics.atBottom
                }
                if metrics.atBottom {
                    showJumpToBottom = false
                    hasUnreadBelow = false
                } else if metrics.farFromBottom && !pinnedToBottom {
                    showJumpToBottom = true
                } else if !metrics.farFromBottom {
                    showJumpToBottom = false
                }
            }
            .overlay(alignment: .bottomTrailing) {
                if showJumpToBottom {
                    T3ScrollToBottomPill(hasUnread: hasUnreadBelow) {
                        HibiHaptics.light()
                        pinnedToBottom = true
                        showJumpToBottom = false
                        hasUnreadBelow = false
                        withAnimation(reduceMotion ? nil : .easeOut(duration: 0.2)) {
                            proxy.scrollTo("t3-detail-bottom", anchor: .bottom)
                        }
                    }
                    .padding(.trailing, 16)
                    .padding(.bottom, 12)
                    .transition(.opacity.combined(with: .scale(scale: 0.92)))
                }
            }
            .refreshable {
                await reload(silent: true, includeDiff: true)
            }
            .scrollDismissesKeyboard(.interactively)
            .onChange(of: streamSig) { _, _ in
                if pinnedToBottom && !userScrolling {
                    Task { @MainActor in
                        await Task.yield()
                        guard pinnedToBottom && !userScrolling else { return }
                        withAnimation(reduceMotion ? nil : HakoniwaTheme.follow) {
                            proxy.scrollTo("t3-detail-bottom", anchor: .bottom)
                        }
                    }
                } else if !pinnedToBottom {
                    hasUnreadBelow = true
                }
            }
            .onChange(of: forceScrollToken) { _, _ in
                pinnedToBottom = true
                showJumpToBottom = false
                hasUnreadBelow = false
                Task { @MainActor in
                    await Task.yield()
                    withAnimation(reduceMotion ? nil : .easeOut(duration: 0.18)) {
                        proxy.scrollTo("t3-detail-bottom", anchor: .bottom)
                    }
                }
            }
            .onReceive(NotificationCenter.default.publisher(for: UIResponder.keyboardDidShowNotification)) { _ in
                guard pinnedToBottom && !userScrolling else { return }
                withAnimation(reduceMotion ? nil : .easeOut(duration: 0.18)) {
                    proxy.scrollTo("t3-detail-bottom", anchor: .bottom)
                }
            }
        }
    }

    private func optimisticUserRow(_ opt: OptimisticUserMessage) -> some View {
        HStack {
            Spacer(minLength: 36)
            VStack(alignment: .trailing, spacing: 5) {
                if !opt.attachments.isEmpty {
                    T3AttachmentThumbnailStrip(
                        attachments: opt.attachments,
                        environmentId: dEnvId,
                        alignment: .trailing,
                        onOpenImage: { img, title in
                            HibiHaptics.light()
                            life.activeLightbox = HakoniwaLightboxItem(image: img, title: title)
                        }
                    )
                }
                if !opt.text.isEmpty {
                    Text(opt.text)
                        .hkFont(15.5)
                        .lineSpacing(3)
                        .foregroundStyle(palette.inkPrimary)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 10)
                        .background(palette.surfaceMuted, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
                }
                Text(opt.confirmed ? "已发送" : "发送中…")
                    .hkFont(11, .medium)
                    .foregroundStyle(palette.inkMuted)
                    .padding(.trailing, 4)
            }
        }
    }

    private func effectiveQueuedMessages(_ d: T3ThreadDetailResponse) -> [T3QueuedMessage] {
        guard !optimisticQueued.isEmpty else { return d.queuedMessages }
        let existing = Set(d.queuedMessages.map { $0.text.trimmingCharacters(in: .whitespacesAndNewlines) })
        let extras = optimisticQueued.filter { !existing.contains($0.text.trimmingCharacters(in: .whitespacesAndNewlines)) }
        return d.queuedMessages + extras
    }

    // MARK: - 报错卡

    private func errorBanner(_ message: String) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            Text("运行报错")
                .hkFont(12, .semibold)
                .foregroundStyle(palette.coral)
            Text(message)
                .hkFont(13.5)
                .foregroundStyle(palette.inkPrimary)
        }
        .padding(13)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(palette.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .strokeBorder(palette.coral.opacity(0.35), lineWidth: 1)
        )
    }

    // MARK: - 排队消息条

    private func queuedMessagesBar(_ queued: [T3QueuedMessage], activeRunId: String) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            SpaceThinRule()
            ForEach(queued) { q in
                HStack(spacing: 8) {
                    Image(systemName: "clock")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(palette.accentText)
                    Text(q.text.isEmpty ? "排队中的消息" : q.text)
                        .hkFont(13)
                        .foregroundStyle(palette.inkPrimary)
                        .lineLimit(1)
                    Spacer()
                    if !activeRunId.isEmpty {
                        Button("插话") {
                            runAction {
                                try await life.t3QueueAction(
                                    threadId: dThreadId,
                                    environmentId: dEnvId,
                                    action: "promote_to_steer",
                                    queuedRunId: q.runId,
                                    targetRunId: activeRunId
                                )
                                await reload(silent: true, includeDiff: false)
                            }
                        }
                        .hkFont(12, .semibold)
                        .foregroundStyle(palette.accentText)
                    }
                    Button {
                        runAction {
                            try await life.t3QueueAction(
                                threadId: dThreadId,
                                environmentId: dEnvId,
                                action: "cancel",
                                queuedRunId: q.runId
                            )
                            await reload(silent: true, includeDiff: false)
                        }
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 11, weight: .bold))
                            .foregroundStyle(palette.inkMuted)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("撤回排队消息")
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 6)
            }
        }
        .background(palette.surface.opacity(0.95))
    }

    // MARK: - 宽敞双行液态玻璃输入栏（上排整行无遮挡输入区 + 下排轻量功能条，对齐聊天页光学质感）

    private var savedReplies: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 12) {
                ForEach(draft.saved) { item in
                    HStack(spacing: 8) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.note).font(.caption).foregroundStyle(palette.inkSecondary)
                            Text(item.text.isEmpty ? (item.attachments.first?.uploaded.name ?? "附件") : item.text)
                                .font(.caption).lineLimit(1).frame(maxWidth: 140, alignment: .leading)
                        }
                        Button(draft.editor.isEmpty ? "取回编辑" : "切换草稿") {
                            draft.edit(item.id)
                            composerFocused = true
                        }
                        .disabled(uploadingAttachment)
                        Button { draft.discard(item.id) } label: {
                            Image(systemName: "xmark.circle").frame(width: 32, height: 40)
                        }
                        .accessibilityLabel("丢弃这份草稿")
                    }
                    .font(.footnote)
                }
            }
            .padding(.horizontal, 12)
        }
    }

    private func composerBar(meta m: T3ThreadSummary) -> some View {
        let trimmed = replyText.trimmingCharacters(in: .whitespacesAndNewlines)
        let hasPayload = !trimmed.isEmpty || !pendingAttachments.isEmpty
        let waiting = m.isWaiting || detail?.activePendingRequest != nil

        return VStack(alignment: .leading, spacing: 6) {
            if !draft.saved.isEmpty { savedReplies }
            if waiting {
                Button("先在问题卡上答复。这里的补充不会作为答案发送。") {
                    composerFocused = false
                    forceScrollToken += 1
                    Task { await reload(silent: true, includeDiff: false) }
                }
                .font(.caption)
                .padding(.horizontal, 14)
            }
            if !pendingAttachments.isEmpty || uploadingAttachment {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(pendingAttachments) { item in
                            ZStack(alignment: .topTrailing) {
                                ZStack {
                                    if let thumb = item.thumbnail {
                                        Image(uiImage: thumb)
                                            .resizable()
                                            .scaledToFill()
                                    } else {
                                        Image(systemName: item.isVideo ? "video.fill" : "doc.fill")
                                            .font(.system(size: 18))
                                            .foregroundStyle(palette.inkMuted)
                                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                                            .background(palette.surfaceMuted)
                                    }
                                    if item.isVideo {
                                        Image(systemName: "play.circle.fill")
                                            .font(.system(size: 20))
                                            .foregroundStyle(.white, .black.opacity(0.55))
                                    }
                                }
                                .frame(width: 52, height: 52)
                                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))

                                Button {
                                    draft.editor.attachments.removeAll { $0.id == item.id }
                                } label: {
                                    Image(systemName: "xmark.circle.fill")
                                        .font(.system(size: 16))
                                        .foregroundStyle(.white, .black.opacity(0.65))
                                }
                                .offset(x: 4, y: -4)
                            }
                        }
                        if uploadingAttachment {
                            ProgressView()
                                .frame(width: 52, height: 52)
                                .background(palette.surfaceMuted, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                        }
                    }
                    .padding(.horizontal, 12)
                    .padding(.top, 6)
                }
            }

            // 第一行：100% 整宽宽敞输入区（彻底告别被按钮挤成一条缝）
            TextField(
                m.isLive ? (sendModeWhileLive == .steer ? "中途插话调整方向…" : "加入排队消息…") : "继续交代下一步…",
                text: Binding(get: { replyText }, set: { replyText = $0 }),
                axis: .vertical
            )
            .focused($composerFocused)
            .lineLimit(1...6)
            .hkFont(16)
            .foregroundStyle(palette.inkPrimary)
            .padding(.horizontal, 14)
            .padding(.top, pendingAttachments.isEmpty && !uploadingAttachment ? 10 : 2)
            .padding(.bottom, 2)

            // 第二行：左侧附件与模式，右侧听写与发送/停止
            HStack(alignment: .center, spacing: 6) {
                Menu {
                    Section("添加媒体与文件") {
                        Button {
                            composerFocused = false
                            showPhotosPicker = true
                        } label: {
                            Label("相册选图 / 视频", systemImage: "photo.on.rectangle.angled")
                        }
                        Button {
                            composerFocused = false
                            showCamera = true
                        } label: {
                            Label("拍照", systemImage: "camera")
                        }
                        Button {
                            composerFocused = false
                            showFileImporter = true
                        } label: {
                            Label("选取文件", systemImage: "folder")
                        }
                        if UIPasteboard.general.hasImages {
                            Button {
                                if let img = UIPasteboard.general.image, let data = img.jpegData(compressionQuality: 0.85) {
                                    upload { key in await uploadImageAttachment(key, data: data, image: img, name: "paste.jpg", mimeType: "image/jpeg") }
                                }
                            } label: {
                                Label("粘贴剪贴板截图", systemImage: "doc.on.clipboard")
                            }
                        }
                    }

                    Section("执行模式") {
                        Button {
                            HibiHaptics.selection()
                            let next = m.isPlanMode ? "default" : "plan"
                            runAction {
                                try await life.configureT3Thread(
                                    threadId: dThreadId,
                                    environmentId: dEnvId,
                                    interactionMode: next
                                )
                                await reload(silent: true, includeDiff: false)
                            }
                        } label: {
                            Label(
                                m.isPlanMode ? "计划模式（已开启）" : "切换为计划模式",
                                systemImage: m.isPlanMode ? "checkmark.circle.fill" : "list.bullet.clipboard"
                            )
                        }
                    }

                    Menu("权限：\(runtimeModeLabel(m.runtimeMode))") {
                        ForEach([
                            ("full-access", "全权限"),
                            ("auto-accept-edits", "自动改文件"),
                            ("approval-required", "每步审批"),
                        ], id: \.0) { code, label in
                            Button {
                                runAction {
                                    try await life.configureT3Thread(
                                        threadId: dThreadId,
                                        environmentId: dEnvId,
                                        runtimeMode: code
                                    )
                                    await reload(silent: true, includeDiff: false)
                                }
                            } label: {
                                if m.runtimeMode == code {
                                    Label(label, systemImage: "checkmark")
                                } else {
                                    Text(label)
                                }
                            }
                        }
                    }
                } label: {
                    Image(systemName: "plus")
                        .font(.system(size: 16.5, weight: .medium))
                        .foregroundStyle(palette.inkPrimary)
                        .frame(width: 32, height: 32)
                        .background(palette.surfaceMuted.opacity(0.85), in: Circle())
                }
                .accessibilityLabel("更多输入与模式选项")

                Button {
                    HibiHaptics.selection()
                    composerFocused = false
                    showModelSheet = true
                } label: {
                    let badge = m.compactModelBadge
                    HStack(spacing: 4) {
                        if m.isPlanMode {
                            Circle().fill(palette.accent).frame(width: 6, height: 6)
                        }
                        Text(badge.isEmpty ? "选模型" : badge)
                            .hkFont(12.5, .medium)
                            .lineLimit(1)
                        Image(systemName: "chevron.down")
                            .font(.system(size: 9, weight: .bold))
                            .foregroundStyle(palette.inkMuted)
                    }
                    .foregroundStyle(m.isPlanMode ? palette.accentText : palette.inkSecondary)
                    .padding(.horizontal, 10)
                    .frame(height: 30)
                    .background(palette.surfaceMuted.opacity(0.72), in: Capsule())
                }
                .buttonStyle(HakoniwaPressStyle())
                .accessibilityLabel(m.compactModelBadge.isEmpty ? "切换模型与思考强度" : "当前模型 \(m.compactModelBadge)，点击切换")

                if m.isLive {
                    Button {
                        HibiHaptics.selection()
                        sendModeWhileLive = (sendModeWhileLive == .steer) ? .queue : .steer
                    } label: {
                        HStack(spacing: 3) {
                            Image(systemName: sendModeWhileLive == .steer ? "bolt.fill" : "clock")
                                .font(.system(size: 10.5, weight: .semibold))
                            Text(sendModeWhileLive.title)
                                .hkFont(12, .semibold)
                        }
                        .foregroundStyle(sendModeWhileLive == .steer ? palette.accentText : palette.inkSecondary)
                        .padding(.horizontal, 9)
                        .frame(height: 30)
                        .background(
                            (sendModeWhileLive == .steer ? palette.accent.opacity(0.14) : palette.surfaceMuted.opacity(0.72)),
                            in: Capsule()
                        )
                    }
                    .buttonStyle(HakoniwaPressStyle())
                    .accessibilityLabel("运行中发送方式：\(sendModeWhileLive.title)，点按切换")
                } else if m.isPlanMode {
                    Text("Plan")
                        .hkFont(11.5, .semibold, mono: true)
                        .foregroundStyle(palette.accentText)
                        .padding(.horizontal, 8)
                        .frame(height: 26)
                        .background(palette.accent.opacity(0.14), in: Capsule())
                }

                Spacer(minLength: 4)

                Button {
                    HibiHaptics.light()
                    toggleDictation()
                } label: {
                    Image(systemName: dictation.isListening ? "waveform.circle.fill" : "mic")
                        .font(.system(size: 17, weight: .medium))
                        .foregroundStyle(dictation.isListening ? palette.coral : palette.inkMuted)
                        .frame(width: 34, height: 34)
                }
                .buttonStyle(.plain)
                .accessibilityLabel(dictation.isListening ? "停止语音听写" : "语音输入")

                if m.isLive && !hasPayload {
                    Button {
                        HibiHaptics.light()
                        runAction {
                            try await life.interruptT3Thread(threadId: m.threadId, environmentId: m.environmentId.isEmpty ? target.environmentId : m.environmentId, activeRunId: m.activeRunId)
                            await reload(silent: true, includeDiff: false)
                        }
                    } label: {
                        Image(systemName: "stop.fill")
                            .font(.system(size: 12, weight: .bold))
                            .foregroundStyle(.white)
                            .frame(width: 34, height: 34)
                            .background(palette.coral, in: Circle())
                    }
                    .buttonStyle(HakoniwaPressStyle())
                    .accessibilityLabel("停止运行")
                } else {
                    Button {
                        sendReply(to: m)
                    } label: {
                        Image(systemName: "arrow.up")
                            .font(.system(size: 14.5, weight: .bold))
                            .foregroundStyle(hasPayload ? palette.inkButtonText : palette.inkMuted)
                            .frame(width: 34, height: 34)
                            .background(hasPayload ? palette.inkButtonFill : palette.surfaceMuted, in: Circle())
                    }
                    .buttonStyle(HakoniwaPressStyle())
                    .disabled(!hasPayload || uploadingAttachment || waiting)
                    .accessibilityLabel("发送")
                }
            }
            .padding(.horizontal, 8)
            .padding(.bottom, 7)
        }
        .spaceComposerSurface()
        .padding(.horizontal, 12)
        .padding(.top, 6)
        .padding(.bottom, 8)
        .background(palette.canvas)
    }

    private func runtimeModeLabel(_ raw: String) -> String {
        switch raw.lowercased() {
        case "approval-required": return "需审批"
        case "auto-accept-edits": return "自动改文件"
        default: return "全权限"
        }
    }

    private func toggleDictation() {
        if dictation.isListening {
            _ = dictation.stopListening()
        } else {
            let key = draftKey
            let base = replyText.trimmingCharacters(in: .whitespacesAndNewlines)
            Task {
                await dictation.startListening { partial in
                    guard !partial.isEmpty, life.owner, loadedTargetID == target.id, draftKey == key else { return }
                    replyText = base.isEmpty ? partial : "\(base) \(partial)"
                }
            }
        }
    }

    private func upload(_ work: @escaping @MainActor (T3ReplyDraft.Key) async -> Void) {
        let key = draftKey
        guard life.owner, loadedTargetID == target.id else { return }
        draft.uploads += 1
        Task {
            await work(key)
            guard key.epoch == life.authEpoch else { return }
            life.t3DraftsByThread[key]?.uploads -= 1
        }
    }

    private func uploadImageAttachment(_ key: T3ReplyDraft.Key, data: Data, image: UIImage?, name: String, mimeType: String) async {
        guard key.epoch == life.authEpoch, life.owner else { return }
        do {
            let uploaded = try await life.uploadT3Attachment(
                data: data,
                name: name,
                mimeType: mimeType,
                environmentId: key.environment
            )
            guard key.epoch == life.authEpoch, life.owner else { return }
            life.t3DraftsByThread[key]?.editor.attachments.append(T3LocalAttachment(uploaded: uploaded, thumbnail: image))
            if loadedTargetID == target.id, key == draftKey { HibiHaptics.light() }
        } catch {
            guard loadedTargetID == target.id, key == draftKey else { return }
            errorMessage = "上传附件失败：\(error.localizedDescription)"
        }
    }

    private func uploadPickedVideo(_ key: T3ReplyDraft.Key, url: URL) async {
        guard key.epoch == life.authEpoch, life.owner else { return }
        do {
            let prepared = try await T3MediaUploadHelper.prepareVideo(at: url)
            guard key.epoch == life.authEpoch, life.owner else { return }
            let uploaded = try await life.uploadT3Attachment(
                data: prepared.data,
                name: prepared.name,
                mimeType: prepared.mimeType,
                environmentId: key.environment
            )
            guard key.epoch == life.authEpoch, life.owner else { return }
            life.t3DraftsByThread[key]?.editor.attachments.append(T3LocalAttachment(uploaded: uploaded, thumbnail: prepared.thumbnail))
            if loadedTargetID == target.id, key == draftKey { HibiHaptics.light() }
        } catch {
            guard loadedTargetID == target.id, key == draftKey else { return }
            errorMessage = "上传视频失败：\(error.localizedDescription)"
        }
    }

    private func uploadPickedFile(_ key: T3ReplyDraft.Key, url: URL) async {
        let accessed = url.startAccessingSecurityScopedResource()
        defer { if accessed { url.stopAccessingSecurityScopedResource() } }
        let ext = url.pathExtension.lowercased()
        if ["mp4", "mov", "m4v", "webm"].contains(ext) {
            await uploadPickedVideo(key, url: url)
            return
        }
        guard key.epoch == life.authEpoch, life.owner else { return }
        do {
            let data = try Data(contentsOf: url)
            let mime = T3MediaUploadHelper.inferMimeType(for: url)
            let thumb = mime.hasPrefix("image/") ? UIImage(data: data) : nil
            let uploaded = try await life.uploadT3Attachment(
                data: data,
                name: url.lastPathComponent.isEmpty ? "file.bin" : url.lastPathComponent,
                mimeType: mime,
                environmentId: key.environment
            )
            guard key.epoch == life.authEpoch, life.owner else { return }
            life.t3DraftsByThread[key]?.editor.attachments.append(T3LocalAttachment(uploaded: uploaded, thumbnail: thumb))
            if loadedTargetID == target.id, key == draftKey { HibiHaptics.light() }
        } catch {
            guard loadedTargetID == target.id, key == draftKey else { return }
            errorMessage = "上传文件失败：\(error.localizedDescription)"
        }
    }

    private func respond(to request: T3PendingRequest, key: T3ReplyDraft.Key, decision: String, answers: [String: T3Answer]) {
        runAction {
            guard life.owner, life.authEpoch == key.epoch else { return }
            do {
                guard loadedTargetID == target.id, key == draftKey, key.thread == dThreadId,
                      (pendingStreamDetail ?? detail)?.activePendingRequest == request else {
                    throw LifeFailure.http(409, "问题已更新，请按新问题答复。")
                }
                try await life.respondT3Thread(threadId: key.thread, environmentId: key.environment,
                                               request: request, decision: decision, answers: answers)
            } catch {
                guard life.owner, life.authEpoch == key.epoch else { return }
                let text = request.questions.compactMap { answers[$0.questionId]?.draft }.joined(separator: "\n")
                life.t3DraftsByThread[key, default: .init()].keepAnswer(text, after: error)
                guard key == draftKey else { return }
                throw error
            }
            if key == draftKey { await reload(silent: true, includeDiff: false) }
        }
    }

    private func sendReply(to shown: T3ThreadSummary) {
        guard !shown.isWaiting, detail?.activePendingRequest == nil else { return }
        let isLive = shown.isLive
        let env = shown.environmentId.isEmpty ? target.environmentId : shown.environmentId
        let key = draftKey
        guard life.owner, loadedTargetID == target.id, key.thread == shown.threadId, key.environment == env,
              let previous = draft.take() else { return }
        let msg = previous.text.trimmingCharacters(in: .whitespacesAndNewlines)
        let atts = previous.attachments.map(\.uploaded)
        if dictation.isListening { _ = dictation.stopListening() }
        HibiHaptics.light()
        errorMessage = nil

        let mode = isLive ? sendModeWhileLive.rawValue : "auto"
        let optId = "opt-\(UUID().uuidString)"
        let displayText = msg.isEmpty ? defaultAttachmentCaption(atts) : msg

        // 0ms 乐观上屏：消息立即出现在气泡流最底部（或排队条里），绝不让用户干等几秒
        if isLive && sendModeWhileLive == .queue {
            optimisticQueued.append(T3QueuedMessage(runId: optId, text: displayText, createdAt: ""))
        } else {
            optimisticMessages.append(OptimisticUserMessage(
                id: optId,
                text: displayText,
                attachments: atts,
                createdAt: Date()
            ))
        }
        forceScrollToken += 1

        let page = loadedTargetID
        Task {
            guard life.authEpoch == key.epoch, life.owner else { return }
            do {
                _ = try await life.sendT3Message(
                    threadId: shown.threadId,
                    environmentId: env,
                    message: msg,
                    mode: mode,
                    activeRunId: shown.activeRunId,
                    attachments: atts
                )
                guard life.owner, key == draftKey, loadedTargetID == page else { return }
                if let idx = optimisticMessages.firstIndex(where: { $0.id == optId }) {
                    optimisticMessages[idx].confirmed = true
                }
                // 服务端已 0ms 唤醒 SSE 流，此处轻拉一次兜底确保快速对账
                await reload(silent: true, includeDiff: false)
            } catch {
                guard life.owner, key.epoch == life.authEpoch else { return }
                life.t3DraftsByThread[key]?.keep(previous, after: error)
                guard key == draftKey, loadedTargetID == page else { return }
                optimisticMessages.removeAll { $0.id == optId }
                optimisticQueued.removeAll { $0.runId == optId }
                if case LifeFailure.http(409, _) = error {
                    await reload(silent: true, includeDiff: false)
                    guard key == draftKey, loadedTargetID == page else { return }
                    errorMessage = error.localizedDescription
                    forceScrollToken += 1
                }
            }
        }
    }

    private func defaultAttachmentCaption(_ atts: [T3MessageAttachment]) -> String {
        if atts.contains(where: { $0.mimeType.hasPrefix("video/") }) { return "请看附上的视频" }
        if atts.contains(where: { $0.mimeType.hasPrefix("image/") || $0.type == "image" }) { return "请看附上的图片" }
        return "请看附上的附件"
    }

    private func runAction(_ work: @escaping () async throws -> Void) {
        guard !acting else { return }
        acting = true
        errorMessage = nil
        Task {
            do {
                try await work()
            } catch {
                if case LifeFailure.http(409, _) = error { await reload(silent: true, includeDiff: false) }
                errorMessage = error.localizedDescription
            }
            acting = false
        }
    }

    private func applyDetail(_ next: T3ThreadDetailResponse) {
        detail = next
        cachedTimeline = T3TimelineBuilder.build(
            messages: next.messages,
            activities: next.activities,
            isThreadLive: next.meta.isLive
        )
        reconcileOptimistic(against: next)
    }

    private func reconcileOptimistic(against next: T3ThreadDetailResponse) {
        if !optimisticMessages.isEmpty {
            let recentUserTexts = next.messages
                .suffix(8)
                .filter(\.isUser)
                .map { $0.text.trimmingCharacters(in: .whitespacesAndNewlines) }
            let now = Date()
            optimisticMessages.removeAll { opt in
                let needle = opt.text.trimmingCharacters(in: .whitespacesAndNewlines)
                if recentUserTexts.contains(where: { $0 == needle || (!needle.isEmpty && $0.contains(needle)) }) {
                    return true
                }
                if opt.confirmed && now.timeIntervalSince(opt.createdAt) > 20 {
                    return true
                }
                return false
            }
        }
        if !optimisticQueued.isEmpty {
            let serverQueued = Set(next.queuedMessages.map { $0.text.trimmingCharacters(in: .whitespacesAndNewlines) })
            let recentUserTexts = Set(next.messages.suffix(6).filter(\.isUser).map { $0.text.trimmingCharacters(in: .whitespacesAndNewlines) })
            optimisticQueued.removeAll { opt in
                let needle = opt.text.trimmingCharacters(in: .whitespacesAndNewlines)
                return serverQueued.contains(needle) || recentUserTexts.contains(needle)
            }
        }
    }

    private func reload(silent: Bool = false, includeDiff: Bool = true) async {
        if !silent { loading = true }
        defer { if !silent { loading = false } }
        let requestBase = pendingStreamDetail ?? detail
        do {
            let fresh = try await life.fetchT3ThreadDetail(
                threadId: target.threadId,
                environmentId: target.environmentId,
                includeDiff: includeDiff
            )
            guard let resolved = fresh.forThreadDisplay(
                over: pendingStreamDetail ?? detail, requestBase: requestBase, includeDiff: includeDiff
            ), life.cacheT3ThreadDetail(resolved) else { return }
            if userScrolling && silent {
                pendingStreamDetail = resolved
            } else {
                pendingStreamDetail = nil
                if detail != resolved { applyDetail(resolved) }
            }
            errorMessage = nil
        } catch {
            if !silent {
                errorMessage = error.localizedDescription
            }
        }
    }

    private func quoteIntoComposer(_ raw: String) {
        let excerptLines = raw
            .components(separatedBy: .newlines)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty }
            .prefix(3)
        let snippet = excerptLines.joined(separator: "\n").prefix(220)
        let quoted = snippet
            .components(separatedBy: .newlines)
            .map { "> \($0)" }
            .joined(separator: "\n")
        if replyText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            replyText = "\(quoted)\n\n"
        } else {
            replyText += "\n\n\(quoted)\n\n"
        }
        composerFocused = true
    }

    private func approveAndImplementPlan(_ plan: T3ThreadPlan, in shown: T3ThreadSummary) {
        let env = shown.environmentId.isEmpty ? target.environmentId : shown.environmentId
        runAction {
            if shown.isPlanMode {
                try await life.configureT3Thread(
                    threadId: shown.threadId,
                    environmentId: env,
                    interactionMode: "default"
                )
            }
            let titlePart = plan.title.isEmpty ? "这份方案" : "方案「\(plan.title)」"
            _ = try await life.sendT3Message(
                threadId: shown.threadId,
                environmentId: env,
                message: "批准\(titlePart)，请按计划直接实施。",
                mode: shown.isLive ? "steer" : "auto",
                activeRunId: shown.isLive ? shown.activeRunId : ""
            )
            HibiHaptics.light()
            forceScrollToken += 1
            await reload(silent: true, includeDiff: false)
        }
    }

    private func quotePlanForRevision(_ plan: T3ThreadPlan) {
        let label = plan.title.isEmpty ? "当前方案" : plan.title
        let prefix = "> 关于方案「\(label)」的修改意见：\n\n"
        replyText = replyText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? prefix : "\(replyText)\n\n\(prefix)"
        composerFocused = true
    }

    private func openFullWorkbench() {
        if dictation.isListening { _ = dictation.stopListening() }
        let title = detail?.meta.title ?? target.title
        life.openFullT3Workbench(environmentId: dEnvId, threadId: dThreadId, title: title)
    }
}

extension T3ThreadDetailResponse {
    /// GET 先读正文，再等 Diff RPC。若期间已收新帧，原样重放的旧正文不能回灌；
    /// 只补同一轮仍缺的 Diff。真正的新投影仍交给 cacheT3ThreadDetail 判断。
    func forThreadDisplay(over current: Self?, requestBase: Self? = nil, includeDiff: Bool = false) -> Self? {
        guard let current else { return self }
        let sameWork = meta.id == current.meta.id && meta.activeRunId == current.meta.activeRunId
            && runs.last?.id == current.runs.last?.id && meta.worktreePath == current.meta.worktreePath
            && meta.branch == current.meta.branch && meta.updatedAt == current.meta.updatedAt
            && meta.status == current.meta.status && runs.last?.status == current.runs.last?.status
        if let base = requestBase, current != base {
            var projection = self
            projection.sampledAt = base.sampledAt
            projection.git = base.git
            if projection == base {
                guard includeDiff, sameWork, let git, current.git == base.git else { return nil }
                var merged = current
                merged.git = git
                return merged
            }
        }
        // 轻量响应可能有工作区摘要而不是 nil；不带 patch 不等于已清空。
        guard !includeDiff, sameWork, let previous = current.git else { return self }
        if let git {
            guard git.cwd == previous.cwd, git.branch == previous.branch,
                  git.filesChanged == previous.filesChanged || git.filesChanged.isEmpty,
                  git.diffFiles.isEmpty, git.diffExcerpt.isEmpty,
                  !previous.diffFiles.isEmpty || !previous.diffExcerpt.isEmpty else { return self }
        }
        var merged = self
        merged.git = previous
        return merged
    }
}

// MARK: - 防重绘消息行（对标原生 T3：长系统提示词自动折叠、无框清晰正文、静默时间与引用）

struct T3EquatableMessageRow: View, Equatable {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.hkPalette) private var palette
    let msg: T3ThreadMessage
    let environmentId: String
    let collapsePromptByDefault: Bool
    let isAutomatedPrompt: Bool
    var isStreaming: Bool = false
    var onCopy: (String) -> Void
    var onQuote: (String) -> Void
    var onOpenImage: (UIImage, String) -> Void

    @State private var promptExpanded = false

    static func == (lhs: Self, rhs: Self) -> Bool {
        lhs.msg == rhs.msg
            && lhs.environmentId == rhs.environmentId
            && lhs.collapsePromptByDefault == rhs.collapsePromptByDefault
            && lhs.isAutomatedPrompt == rhs.isAutomatedPrompt
            && lhs.isStreaming == rhs.isStreaming
    }

    var body: some View {
        if msg.isUser {
            userRow
        } else {
            assistantRow
        }
    }

    private var userRow: some View {
        HStack {
            Spacer(minLength: 36)
            VStack(alignment: .trailing, spacing: 5) {
                if !msg.attachments.isEmpty {
                    T3AttachmentThumbnailStrip(
                        attachments: msg.attachments,
                        environmentId: environmentId,
                        alignment: .trailing,
                        onOpenImage: onOpenImage
                    )
                }
                if !msg.text.isEmpty {
                    if collapsePromptByDefault && !promptExpanded {
                        Button {
                            HibiHaptics.selection()
                            withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) { promptExpanded = true }
                        } label: {
                            HStack(spacing: 6) {
                                Image(systemName: isAutomatedPrompt ? "cpu" : "text.bubble")
                                    .font(.system(size: 12))
                                    .foregroundStyle(palette.inkMuted)
                                if isAutomatedPrompt {
                                    Text("Agent")
                                        .hkFont(13, .semibold)
                                        .foregroundStyle(palette.inkPrimary)
                                }
                                Text(firstLineSummary(msg.text))
                                    .hkFont(13.5)
                                    .foregroundStyle(palette.inkSecondary)
                                    .lineLimit(1)
                                Image(systemName: "chevron.down")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundStyle(palette.inkMuted)
                            }
                            .padding(.horizontal, 13)
                            .padding(.vertical, 9)
                            .background(palette.surfaceMuted, in: Capsule())
                        }
                        .buttonStyle(.plain)
                    } else {
                        VStack(alignment: .trailing, spacing: 5) {
                            Text(msg.text)
                                .hkFont(15.5)
                                .lineSpacing(3)
                                .foregroundStyle(palette.inkPrimary)
                                .padding(.horizontal, 14)
                                .padding(.vertical, 10)
                                .background(palette.surfaceMuted, in: RoundedRectangle(cornerRadius: 18, style: .continuous))

                            HStack(spacing: 8) {
                                if collapsePromptByDefault {
                                    Button("收起") {
                                        withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) { promptExpanded = false }
                                    }
                                    .hkFont(11.5, .medium)
                                    .foregroundStyle(palette.inkMuted)
                                }
                                let clock = T3TimeFormat.shortClock(msg.createdAt)
                                if !clock.isEmpty {
                                    Text(clock)
                                        .hkFont(11, .regular, mono: true)
                                        .foregroundStyle(palette.inkMuted)
                                }
                                Button {
                                    onCopy(msg.text)
                                } label: {
                                    Image(systemName: "doc.on.doc")
                                        .font(.system(size: 11))
                                        .foregroundStyle(palette.inkMuted)
                                }
                                .buttonStyle(.plain)
                            }
                            .padding(.trailing, 4)
                        }
                    }
                }
            }
        }
    }

    private var assistantRow: some View {
        VStack(alignment: .leading, spacing: 6) {
            if !msg.attachments.isEmpty {
                T3AttachmentThumbnailStrip(
                    attachments: msg.attachments,
                    environmentId: environmentId,
                    alignment: .leading,
                    onOpenImage: onOpenImage
                )
            }
            if !msg.text.isEmpty {
                ChatMarkdownView(text: msg.text, isStreaming: isStreaming)
            }
            HStack(spacing: 12) {
                let clock = T3TimeFormat.shortClock(msg.createdAt)
                if !clock.isEmpty {
                    Text(clock)
                        .hkFont(11, .regular, mono: true)
                        .foregroundStyle(palette.inkMuted)
                }
                if !msg.text.isEmpty {
                    Button {
                        onCopy(msg.text)
                    } label: {
                        Image(systemName: "doc.on.doc")
                            .font(.system(size: 11.5))
                            .foregroundStyle(palette.inkMuted)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("复制这条回复")

                    Button {
                        onQuote(msg.text)
                    } label: {
                        HStack(spacing: 3) {
                            Image(systemName: "text.quote")
                                .font(.system(size: 11))
                            Text("引用")
                                .hkFont(11.5, .medium)
                        }
                        .foregroundStyle(palette.inkMuted)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("引用这条回复并评论")
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func firstLineSummary(_ raw: String) -> String {
        let cleaned = raw
            .components(separatedBy: .newlines)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .first(where: { !$0.isEmpty }) ?? raw
        return String(cleaned.prefix(44))
    }
}

// MARK: - 无框编辑级时间线元素（对标原生 T3：运行计时条 / 折叠工具摘要 / 轻思考行 / 当前执行行）

struct T3WorkingTimerRow: View {
    @Environment(\.hkPalette) private var palette
    let startedAt: String

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            TimelineView(.periodic(from: .now, by: 1)) { ctx in
                let elapsed = T3TimeFormat.elapsed(since: startedAt, now: ctx.date)
                Text(elapsed.isEmpty ? "正在运行…" : "已运行 \(elapsed)")
                    .hkFont(13, .medium, mono: true)
                    .foregroundStyle(palette.inkMuted)
            }
            SpaceThinRule()
        }
        .padding(.top, 2)
    }
}

struct T3WorkSummaryRow: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.hkPalette) private var palette
    let summary: String
    let items: [T3ThreadActivity]

    @State private var expanded = false
    @State private var openItemIDs: Set<String> = []

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button {
                HibiHaptics.selection()
                withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) { expanded.toggle() }
            } label: {
                HStack(spacing: 7) {
                    Image(systemName: "hammer")
                        .font(.system(size: 12, weight: .regular))
                        .foregroundStyle(palette.inkMuted)
                    Text(summary)
                        .hkFont(13.5, .regular)
                        .foregroundStyle(palette.inkMuted)
                        .lineLimit(1)
                    Spacer(minLength: 4)
                    Image(systemName: expanded ? "chevron.up" : "chevron.down")
                        .font(.system(size: 10.5, weight: .medium))
                        .foregroundStyle(palette.inkMuted.opacity(0.8))
                }
                .padding(.vertical, 3)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if expanded {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(items.suffix(30)) { act in
                        let isOpen = openItemIDs.contains(act.id)
                        VStack(alignment: .leading, spacing: 5) {
                            Button {
                                withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                                    if isOpen { openItemIDs.remove(act.id) } else { openItemIDs.insert(act.id) }
                                }
                            } label: {
                                HStack(alignment: .center, spacing: 7) {
                                    Image(systemName: act.iconName)
                                        .font(.system(size: 11.5))
                                        .foregroundStyle(act.isFailed ? palette.coral : palette.inkMuted)
                                        .frame(width: 15)
                                    Text(act.title)
                                        .hkFont(13, .medium)
                                        .foregroundStyle(act.isFailed ? palette.coral : palette.inkSecondary)
                                        .lineLimit(1)
                                    Spacer(minLength: 4)
                                    if !act.detail.isEmpty {
                                        Image(systemName: isOpen ? "chevron.up" : "chevron.down")
                                            .font(.system(size: 9.5, weight: .semibold))
                                            .foregroundStyle(palette.inkMuted.opacity(0.7))
                                    }
                                }
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)

                            if isOpen && !act.detail.isEmpty {
                                ScrollView(.horizontal, showsIndicators: false) {
                                    Text(act.detail)
                                        .font(.system(size: 11.5, design: .monospaced))
                                        .foregroundStyle(palette.inkSecondary)
                                        .padding(10)
                                }
                                .background(palette.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                            }
                        }
                    }
                }
                .padding(.leading, 10)
                .overlay(alignment: .leading) {
                    Rectangle()
                        .fill(palette.divider)
                        .frame(width: 1.5)
                        .padding(.leading, 2)
                }
                .padding(.vertical, 2)
            }
        }
    }
}

struct T3ReasoningLine: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.hkPalette) private var palette
    let activity: T3ThreadActivity
    @State private var expanded = false

    var body: some View {
        let bodyText = activity.detail.isEmpty ? activity.summary : activity.detail
        Button {
            withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) { expanded.toggle() }
        } label: {
            HStack(alignment: .top, spacing: 7) {
                Image(systemName: "brain")
                    .font(.system(size: 12.5))
                    .foregroundStyle(palette.inkMuted)
                    .padding(.top, 2)
                Text(bodyText)
                    .hkFont(13.5)
                    .lineSpacing(2.5)
                    .foregroundStyle(palette.inkMuted)
                    .lineLimit(expanded ? nil : 3)
                    .multilineTextAlignment(.leading)
                Spacer(minLength: 0)
            }
            .padding(.vertical, 2)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

struct T3LiveStepRow: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.hkPalette) private var palette
    let activity: T3ThreadActivity
    @State private var expanded = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button {
                guard !activity.detail.isEmpty else { return }
                withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) { expanded.toggle() }
            } label: {
                HStack(spacing: 7) {
                    Image(systemName: activity.iconName)
                        .font(.system(size: 12.5))
                        .foregroundStyle(palette.inkSecondary)
                    Text(activity.title)
                        .hkFont(13.5, .medium)
                        .foregroundStyle(palette.inkSecondary)
                        .lineLimit(1)
                    T3BreathingDot(color: palette.mint)
                    Spacer(minLength: 4)
                    if !activity.detail.isEmpty {
                        Image(systemName: expanded ? "chevron.up" : "chevron.down")
                            .font(.system(size: 10.5, weight: .medium))
                            .foregroundStyle(palette.inkMuted)
                    }
                }
                .padding(.vertical, 3)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if expanded && !activity.detail.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    Text(activity.detail)
                        .font(.system(size: 11.5, design: .monospaced))
                        .foregroundStyle(palette.inkSecondary)
                        .padding(10)
                }
                .background(palette.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            }
        }
    }
}

struct T3BreathingDot: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    let color: Color
    @State private var dim = false

    var body: some View {
        Circle()
            .fill(color)
            .frame(width: 6, height: 6)
            .opacity(!reduceMotion && dim ? 0.25 : 0.95)
            .animation(reduceMotion ? nil : .easeInOut(duration: 0.9).repeatForever(autoreverses: true), value: dim)
            .onChange(of: reduceMotion, initial: true) { _, reduced in dim = !reduced }
    }
}

// MARK: - 完整多题问答与权限审批卡

struct T3PendingRequestView: View {
    @Environment(\.hkPalette) private var palette
    let request: T3PendingRequest
    let acting: Bool
    var onRespond: (String, [String: T3Answer]) -> Void
    var onSaveDraft: (String) -> Void
    var onOpenWorkbench: () -> Void

    @State private var selections: [String: Set<Int>] = [:]
    @State private var customTexts: [String: String] = [:]
    @State private var singleCustomText = ""
    @State private var showSingleCustom = false

    private var hasMultiQuestions: Bool {
        request.questions.count > 1 || (request.questions.count == 1 && request.questions[0].multiSelect)
    }

    var body: some View {
        SpaceContentCard(padding: 15) {
            VStack(alignment: .leading, spacing: 12) {
                HStack(spacing: 6) {
                    Circle().fill(palette.accent).frame(width: 7, height: 7)
                    Text(request.isApproval ? "需要你的权限审批" : "等你拍板才能继续")
                        .hkFont(12.5, .semibold)
                        .foregroundStyle(palette.accentText)
                }

                if !hasMultiQuestions {
                    Text(request.isApproval ? request.displayPrompt : request.questions.first?.question ?? request.displayPrompt)
                        .hkFont(15, .medium)
                        .lineSpacing(3)
                        .foregroundStyle(palette.inkPrimary)
                }

                if !request.detail.isEmpty {
                    ScrollView(.horizontal, showsIndicators: false) {
                        Text(request.detail)
                            .font(.system(size: 12, design: .monospaced))
                            .foregroundStyle(palette.inkSecondary)
                            .textSelection(.enabled)
                            .padding(10)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(palette.canvas, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                }

                if !request.canRespond {
                    SpaceQuietButton(label: "请到工作台核对完整问题", action: onOpenWorkbench)
                } else if request.isApproval {
                    approvalButtonsBody
                } else if hasMultiQuestions {
                    multiQuestionBody
                } else {
                    singleQuestionOptionsBody
                }
            }
        }
        .disabled(acting)
        .opacity(acting ? 0.6 : 1)
        .onDisappear {
            let texts = request.questions.compactMap { customTexts[$0.questionId] } + [singleCustomText]
            let text = texts.filter { !$0.isEmpty }.joined(separator: "\n")
            if !text.isEmpty { onSaveDraft(text) }
            customTexts = [:]
            singleCustomText = ""
        }
    }

    private var multiQuestionBody: some View {
        VStack(alignment: .leading, spacing: 14) {
            ForEach(Array(request.questions.enumerated()), id: \.element.id) { idx, q in
                let qid = q.questionId
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 5) {
                        Text("\(idx + 1).")
                            .hkFont(13, .bold, mono: true)
                            .foregroundStyle(palette.accentText)
                        Text(q.question)
                            .hkFont(14.5, .semibold)
                            .foregroundStyle(palette.inkPrimary)
                    }
                    if q.multiSelect || !q.required {
                        Text([q.multiSelect ? (q.minSelections > 1 ? "至少选 \(q.minSelections) 项" : "可多选") : "",
                              q.canSelectNone ? "可不选" : (q.required ? "" : "选填")].filter { !$0.isEmpty }.joined(separator: " · "))
                            .hkFont(11.5)
                            .foregroundStyle(palette.inkMuted)
                    }
                    ForEach(Array(q.optionItems.enumerated()), id: \.offset) { index, opt in
                        let picked = selections[qid]?.contains(index) == true
                        answerChoice(q.caption(for: opt), picked: picked) {
                            HibiHaptics.selection()
                            var set = selections[qid] ?? []
                            if picked { set.remove(index) }
                            else if q.multiSelect { set.insert(index) }
                            else { set = [index] }
                            selections[qid] = set
                        }
                        .disabled(!q.multiSelect && !(customTexts[qid] ?? "").isEmpty)
                    }
                    if q.allowCustomAnswer && (q.multiSelect || selections[qid, default: []].isEmpty) {
                        TextField(q.optionItems.isEmpty ? "写清楚你的答复…" : "自定义答复…", text: Binding(
                            get: { customTexts[qid] ?? "" },
                            set: { customTexts[qid] = $0 }
                        ))
                        .hkFont(13.5)
                        .foregroundStyle(palette.inkPrimary)
                        .padding(.horizontal, 12)
                        .frame(minHeight: 36)
                        .background(palette.canvas, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                    }
                }
            }

            let compiled = compileMultiAnswers()
            SpaceActionPill(label: "提交全部答复", style: .primary) {
                guard request.acceptsAnswers(compiled) else { return }
                customTexts = [:]
                selections = [:]
                onRespond("", compiled)
            }
            .disabled(!request.acceptsAnswers(compiled))
            .opacity(request.acceptsAnswers(compiled) ? 1 : 0.5)
        }
    }

    private func compileMultiAnswers() -> [String: T3Answer] {
        var out: [String: T3Answer] = [:]
        for q in request.questions {
            let qid = q.questionId
            var parts = q.optionItems.indices.filter { selections[qid]?.contains($0) == true }
                .map { q.optionItems[$0].value }
            let extra = (customTexts[qid] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            if !extra.isEmpty { parts.append(extra) }
            if let first = parts.first {
                out[qid] = q.multiSelect ? .multiple(parts) : .single(first)
            } else if q.required && q.canSelectNone {
                out[qid] = .multiple([])
            }
        }
        return out
    }

    // 流式胶囊以无限宽测量，长选项会把用于区分的末尾挤出屏幕。
    private func answerChoice(_ caption: String, picked: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(verbatim: caption)
                .hkFont(14, picked ? .semibold : .medium)
                .foregroundStyle(picked ? palette.inkButtonText : palette.inkPrimary)
                .multilineTextAlignment(.leading)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, minHeight: 32, alignment: .leading)
                .padding(.horizontal, 12)
                .padding(.vertical, 6)
                .background(picked ? palette.inkButtonFill : palette.canvas, in: RoundedRectangle(cornerRadius: 12))
        }
        .buttonStyle(HakoniwaPressStyle())
        .accessibilityAddTraits(picked ? .isSelected : [])
    }

    @ViewBuilder
    private var singleQuestionOptionsBody: some View {
        let firstQid = request.questions.first?.questionId ?? ""
        if showSingleCustom || request.effectiveOptions.isEmpty {
            HStack(spacing: 8) {
                TextField("写清楚你的答复…", text: $singleCustomText)
                    .hkFont(14.5)
                    .foregroundStyle(palette.inkPrimary)
                    .padding(.horizontal, 13)
                    .frame(minHeight: 38)
                    .background(palette.canvas, in: Capsule())
                SpaceActionPill(label: "发送", style: .primary) {
                    let val = singleCustomText.trimmingCharacters(in: .whitespacesAndNewlines)
                    guard !val.isEmpty else { return }
                    singleCustomText = ""
                    showSingleCustom = false
                    onRespond("", [firstQid: .single(val)])
                }
            }
            if !request.effectiveOptions.isEmpty {
                SpaceQuietButton(label: "取消") { showSingleCustom = false; singleCustomText = "" }
            }
        } else {
            if let q = request.questions.first {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(Array(q.optionItems.enumerated()), id: \.offset) { _, opt in
                        answerChoice(q.caption(for: opt), picked: false) {
                            onRespond("", [firstQid: .single(opt.value)])
                        }
                    }
                    if q.allowCustomAnswer {
                        SpaceQuietButton(label: "自己写一句") { showSingleCustom = true }
                    }
                }
            }
        }
    }

    private var approvalButtonsBody: some View {
        WrappingFlowRow(spacing: 8) {
            SpaceActionPill(label: "同意这次", style: .primary) {
                onRespond("accept", [:])
            }
            SpaceActionPill(label: "本会话允许", style: .secondary) {
                onRespond("acceptForSession", [:])
            }
            SpaceQuietButton(label: "拒绝", tone: palette.coral) {
                onRespond("decline", [:])
            }
            SpaceQuietButton(label: "网页工作台…") {
                onOpenWorkbench()
            }
        }
    }
}


// MARK: - 计划草案卡（Plan Mode Proposed Plan）

struct T3ProposedPlanCard: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.hkPalette) private var palette
    let plan: T3ThreadPlan
    var awaitingReply = false
    let acting: Bool
    var onImplement: () -> Void
    var onRequestChanges: () -> Void

    @State private var expanded = false

    var body: some View {
        SpaceContentCard(padding: 15) {
            VStack(alignment: .leading, spacing: 11) {
                HStack(spacing: 7) {
                    Image(systemName: "list.bullet.clipboard")
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(palette.accentText)
                    Text(plan.title.isEmpty ? "实施方案草案" : plan.title)
                        .hkFont(15, .semibold)
                        .foregroundStyle(palette.inkPrimary)
                        .lineLimit(2)
                    Spacer()
                    if !plan.markdown.isEmpty {
                        Button {
                            withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) { expanded.toggle() }
                        } label: {
                            Text(expanded ? "收起" : "展开全文")
                                .hkFont(12, .medium)
                                .foregroundStyle(palette.accentText)
                        }
                        .buttonStyle(.plain)
                    }
                }

                if !plan.markdown.isEmpty {
                    let preview = expanded ? plan.markdown : String(plan.markdown.prefix(420))
                    ChatMarkdownView(text: preview + (!expanded && plan.markdown.count > 420 ? "\n…" : ""))
                        .textSelection(.enabled)
                } else if !plan.steps.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        ForEach(plan.steps) { st in
                            HStack(alignment: .top, spacing: 7) {
                                Image(systemName: st.isDone ? "checkmark.circle.fill" : (st.isActive ? "circle.inset.filled" : "circle"))
                                    .font(.system(size: 12))
                                    .foregroundStyle(st.isDone ? palette.mint : (st.isActive ? palette.accentText : palette.inkMuted))
                                    .padding(.top, 2)
                                Text(st.text)
                                    .hkFont(13.5)
                                    .foregroundStyle(palette.inkPrimary)
                            }
                        }
                    }
                }

                if awaitingReply {
                    Text("先处理下方请求，再确认方案")
                        .hkFont(13)
                        .foregroundStyle(palette.inkSecondary)
                } else {
                    HStack(spacing: 9) {
                        SpaceActionPill(label: "批准并按计划实施", style: .primary) {
                            onImplement()
                        }
                        SpaceActionPill(label: "提修改意见", style: .secondary) {
                            onRequestChanges()
                        }
                    }
                }
            }
        }
        .disabled(acting)
        .opacity(acting ? 0.6 : 1)
    }
}

// MARK: - 子代理并发进度卡

struct T3SubagentsCard: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.hkPalette) private var palette
    let subagents: [T3SubagentSummary]
    var onOpenChild: (T3SubagentSummary) -> Void

    @State private var expanded = true

    private var runningCount: Int { subagents.filter(\.isRunning).count }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Button {
                HibiHaptics.selection()
                withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) { expanded.toggle() }
            } label: {
                HStack(spacing: 8) {
                    Image(systemName: "person.2")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(runningCount > 0 ? palette.mint : palette.inkMuted)
                    Text(runningCount > 0 ? "子代理 · \(runningCount)/\(subagents.count) 运行中" : "子代理 · \(subagents.count) 项")
                        .hkFont(13, .semibold)
                        .foregroundStyle(palette.inkPrimary)
                    Spacer()
                    Image(systemName: expanded ? "chevron.up" : "chevron.down")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(palette.inkMuted)
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 9)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if expanded {
                SpaceThinRule().padding(.horizontal, 12)
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(Array(subagents.enumerated()), id: \.element.id) { idx, sa in
                        Button {
                            onOpenChild(sa)
                        } label: {
                            HStack(spacing: 9) {
                                if sa.isRunning {
                                    ProgressView().controlSize(.mini).tint(palette.mint)
                                } else if sa.isFailed {
                                    Image(systemName: "exclamationmark.triangle.fill")
                                        .font(.system(size: 11))
                                        .foregroundStyle(palette.coral)
                                } else {
                                    Image(systemName: "checkmark.circle.fill")
                                        .font(.system(size: 11))
                                        .foregroundStyle(palette.mint)
                                }
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(sa.title)
                                        .hkFont(13, .medium)
                                        .foregroundStyle(palette.inkPrimary)
                                        .lineLimit(1)
                                    if !sa.lastError.isEmpty {
                                        Text(sa.lastError)
                                            .hkFont(11.5)
                                            .foregroundStyle(palette.coral)
                                            .lineLimit(1)
                                    } else if !sa.prompt.isEmpty && sa.prompt != sa.title {
                                        Text(sa.prompt)
                                            .hkFont(11.5)
                                            .foregroundStyle(palette.inkMuted)
                                            .lineLimit(1)
                                    }
                                }
                                Spacer(minLength: 6)
                                if !sa.threadId.isEmpty {
                                    Image(systemName: "chevron.right")
                                        .font(.system(size: 10, weight: .semibold))
                                        .foregroundStyle(palette.inkMuted.opacity(0.65))
                                }
                            }
                            .padding(.horizontal, 12)
                            .padding(.vertical, 8)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .disabled(sa.threadId.isEmpty)

                        if idx < subagents.count - 1 {
                            SpaceThinRule().padding(.leading, 32)
                        }
                    }
                }
            }
        }
        .background(palette.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .strokeBorder(runningCount > 0 ? palette.mint.opacity(0.32) : palette.divider, lineWidth: 0.75)
        )
    }
}

// MARK: - 消息内联图片缩略图（点按拉起原生全屏缩放灯箱）

struct T3AttachmentThumbnailStrip: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    let attachments: [T3MessageAttachment]
    let environmentId: String
    var alignment: HorizontalAlignment = .leading
    var onOpenImage: (UIImage, String) -> Void

    var body: some View {
        let images = attachments.filter { $0.mimeType.hasPrefix("image/") || $0.type == "image" }
        let files = attachments.filter { !($0.mimeType.hasPrefix("image/") || $0.type == "image") }

        VStack(alignment: alignment, spacing: 6) {
            if !images.isEmpty {
                HStack(spacing: 8) {
                    ForEach(images) { att in
                        T3RemoteAttachmentThumb(
                            attachment: att,
                            environmentId: environmentId,
                            onTap: onOpenImage
                        )
                        .id(environmentId)
                    }
                }
            }
            if !files.isEmpty {
                HStack(spacing: 6) {
                    ForEach(files) { att in
                        let isVid = att.mimeType.hasPrefix("video/")
                        HStack(spacing: 4) {
                            Image(systemName: isVid ? "video.fill" : "paperclip")
                                .font(.system(size: 11))
                            Text(att.name)
                                .hkFont(11.5, .medium)
                                .lineLimit(1)
                        }
                        .foregroundStyle(palette.inkSecondary)
                        .padding(.horizontal, 9)
                        .padding(.vertical, 5)
                        .background(palette.surfaceMuted, in: Capsule())
                    }
                }
            }
        }
    }
}

private struct T3RemoteAttachmentThumb: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    let attachment: T3MessageAttachment
    let environmentId: String
    var onTap: (UIImage, String) -> Void

    @State private var loadedImage: UIImage?
    @State private var failed = false

    @State private var request = 0
    @State private var openingTarget: String?
    private var opening: Bool { openingTarget != nil }

    var body: some View {
        Group {
            if let img = loadedImage {
                Button(action: open) {
                    Image(uiImage: img)
                        .resizable()
                        .scaledToFill()
                        .frame(width: 112, height: 112)
                        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .strokeBorder(palette.divider, lineWidth: 0.75)
                        )
                }
                .buttonStyle(.plain)
                .accessibilityLabel("\(attachment.name)，点开看大图")
            } else {
                // 失败和重试期间仍保持原尺寸，避免把对话滚离原处。
                ZStack {
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .fill(palette.surfaceMuted)
                    if failed {
                        Button(action: open) {
                            VStack(spacing: 4) {
                                Image(systemName: "arrow.clockwise")
                                Text("没取到 · 点此重试").hkFont(10.5)
                            }
                            .foregroundStyle(palette.inkSecondary)
                            .frame(width: 112, height: 112)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("\(attachment.name)，加载失败，点此重试")
                    } else {
                        Image(systemName: "photo")
                            .font(.system(size: 18))
                            .foregroundStyle(palette.inkMuted)
                    }
                }
                .frame(width: 112, height: 112)
                .overlay(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .strokeBorder(palette.divider, lineWidth: 0.75)
                )
            }
        }
        .disabled(opening)
        .overlay { if opening { ProgressView().padding(8).background(.thinMaterial, in: Circle()) } }
        .task(id: request) {
            if !opening { loadedImage = nil }
            failed = false
            let image = await life.loadT3AttachmentImage(
                attachmentId: attachment.id,
                environmentId: environmentId,
                mimeType: attachment.mimeType
            )
            guard !Task.isCancelled else { return }
            defer { openingTarget = nil }
            if let openingTarget, life.activeT3Target?.id != openingTarget { return }
            loadedImage = image
            failed = image == nil
            if opening, let image { onTap(image, attachment.name) }
        }
        .onDisappear { openingTarget = nil }
    }

    private func open() {
        guard !opening, let target = life.activeT3Target else { return }
        openingTarget = target.id
        request += 1
    }
}

/// 供工坊详情与新建页共用的视频首帧缩略图生成、超限自动 720p 压缩与 MIME 推断工具。
enum T3MediaUploadHelper {
    struct PreparedUpload {
        var data: Data
        var name: String
        var mimeType: String
        var thumbnail: UIImage?
    }

    static let maxUploadBytes = 48 * 1024 * 1024

    static func inferMimeType(for url: URL) -> String {
        switch url.pathExtension.lowercased() {
        case "mp4", "m4v": return "video/mp4"
        case "mov": return "video/quicktime"
        case "webm": return "video/webm"
        case "jpg", "jpeg": return "image/jpeg"
        case "png": return "image/png"
        case "webp": return "image/webp"
        case "gif": return "image/gif"
        case "heic": return "image/heic"
        case "pdf": return "application/pdf"
        case "json": return "application/json"
        case "txt", "md", "log", "swift", "py", "ts", "js": return "text/plain"
        default: return "application/octet-stream"
        }
    }

    static func prepareVideo(at url: URL) async throws -> PreparedUpload {
        let thumb = await generateVideoThumbnail(at: url)
        let originalSize = (try? FileManager.default.attributesOfItem(atPath: url.path)[.size] as? Int) ?? 0
        var targetURL = url
        var cleanupURL: URL? = nil
        var mime = inferMimeType(for: url)
        var filename = url.lastPathComponent.isEmpty ? "video.mp4" : url.lastPathComponent

        if originalSize > maxUploadBytes {
            if let compressed = await compressVideoTo720p(sourceURL: url) {
                targetURL = compressed
                cleanupURL = compressed
                mime = "video/mp4"
                let stem = (filename as NSString).deletingPathExtension
                filename = "\(stem.isEmpty ? "video" : stem).mp4"
            }
        }
        defer {
            if let cleanupURL { try? FileManager.default.removeItem(at: cleanupURL) }
        }
        let data = try Data(contentsOf: targetURL)
        guard data.count <= 50 * 1024 * 1024 else {
            throw LifeFailure.http(413, "视频超过 50 MB 上限，请先裁短后再发送")
        }
        if !mime.hasPrefix("video/") {
            mime = "video/mp4"
        }
        return PreparedUpload(data: data, name: filename, mimeType: mime, thumbnail: thumb)
    }

    static func generateVideoThumbnail(at url: URL) async -> UIImage? {
        let asset = AVURLAsset(url: url)
        let gen = AVAssetImageGenerator(asset: asset)
        gen.appliesPreferredTrackTransform = true
        gen.maximumSize = CGSize(width: 240, height: 240)
        return await withCheckedContinuation { cont in
            gen.generateCGImageAsynchronously(for: .zero) { cgImage, _, _ in
                if let cgImage {
                    cont.resume(returning: UIImage(cgImage: cgImage))
                } else {
                    cont.resume(returning: nil)
                }
            }
        }
    }

    private static func compressVideoTo720p(sourceURL: URL) async -> URL? {
        let asset = AVURLAsset(url: sourceURL)
        guard let session = AVAssetExportSession(asset: asset, presetName: AVAssetExportPreset1280x720) else {
            return nil
        }
        let dst = FileManager.default.temporaryDirectory.appendingPathComponent("t3-vid-\(UUID().uuidString).mp4")
        session.outputURL = dst
        session.outputFileType = .mp4
        session.shouldOptimizeForNetworkUse = true
        return await withCheckedContinuation { cont in
            session.exportAsynchronously {
                if session.status == .completed {
                    cont.resume(returning: dst)
                } else {
                    try? FileManager.default.removeItem(at: dst)
                    cont.resume(returning: nil)
                }
            }
        }
    }
}

// MARK: - 悬浮回到底部胶囊（智能滚底，绝不硬拽历史阅读）

private struct T3ScrollToBottomPill: View {
    @Environment(\.hkPalette) private var palette
    let hasUnread: Bool
    var onTap: () -> Void

    var body: some View {
        Button(action: onTap) {
            HStack(spacing: 5) {
                if hasUnread {
                    Circle()
                        .fill(palette.accent)
                        .frame(width: 6, height: 6)
                }
                Image(systemName: "arrow.down")
                    .font(.system(size: 12, weight: .semibold))
                if hasUnread {
                    Text("新输出")
                        .hkFont(12, .semibold)
                }
            }
            .foregroundStyle(palette.inkPrimary)
            .padding(.horizontal, hasUnread ? 12 : 10)
            .frame(height: 34)
            .background(palette.surface.opacity(0.95), in: Capsule())
            .overlay(Capsule().strokeBorder(palette.divider, lineWidth: 0.75))
            .shadow(color: Color.black.opacity(0.08), radius: 6, y: 2)
        }
        .buttonStyle(HakoniwaPressStyle())
        .accessibilityLabel("回到底部")
    }
}
