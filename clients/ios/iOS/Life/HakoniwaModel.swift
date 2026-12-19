import Foundation
import Observation
import SwiftUI
import UIKit

struct PendingAttachment: Identifiable, Equatable {
    var id: String
    var name: String
    var thumbnail: UIImage?
    var isImage: Bool = true
    var mime: String = "image/jpeg"
}

struct ChatLiveState: Equatable {
    var assistantID: Int
    var threadID: Int
    var status: String = "在听…"
    var thinking: String = ""
    var said: String = ""
    var beats: [String] = []
    var text: String = ""
    var steps: [ChatStep] = []
    var steers: [String] = []
    var lastSeq: Int = 0
}

struct ChatScopeContext: Equatable {
    var area: String
    var object: String
    var label: String
    var kitSnapshot: Data? = nil
    var focusKind: String? = nil
    var focusSubtitle: String? = nil
    var focusSummary: String? = nil
}

/// 主舞台 `NavigationStack` 唯一路由栈：统一承载二级空间与 T3 工坊父/子代理会话栈。
enum StageNavRoute: Hashable {
    case space(MuseSpaceKind)
    case t3Thread(T3ThreadJumpTarget)
}

/// 手表拍板动作命中 `butler` 条目时的真实接口分流结果。
enum WatchButlerResolution: Equatable {
    case reply(answer: String)
    case decide(decision: String)
}

@Observable
@MainActor
final class HakoniwaModel {
    static let shared = HakoniwaModel()
    static let appearanceKey = "muse.appearanceMode.v1"

    // MARK: - 四格纯图标导航、统一路由栈与活头像状态
    var selectedTab: AppTab = .chat
    var stagePath: [StageNavRoute] = []
    var morePath: [MuseSpaceKind] {
        get {
            stagePath.compactMap {
                if case let .space(kind) = $0 { return kind }
                return nil
            }
        }
        set {
            stagePath = newValue.map(StageNavRoute.space)
        }
    }
    var t3TargetStack: [T3ThreadJumpTarget] {
        get {
            stagePath.compactMap {
                if case let .t3Thread(target) = $0 { return target }
                return nil
            }
        }
        set {
            stagePath = newValue.map(StageNavRoute.t3Thread)
        }
    }
    var activeT3Target: T3ThreadJumpTarget? {
        get { t3TargetStack.last }
        set {
            if let target = newValue {
                stagePath = [.t3Thread(target)]
            } else {
                stagePath.removeAll {
                    if case .t3Thread = $0 { return true }
                    return false
                }
            }
        }
    }
    var celebratingAvatar = false
    @ObservationIgnored private let appearanceDefaults: UserDefaults
    var appearanceMode: HakoniwaAppearanceMode = .system {
        didSet {
            appearanceDefaults.set(appearanceMode.rawValue, forKey: Self.appearanceKey)
        }
    }
    var owner = false {
        didSet {
            if oldValue && !owner {
                attachmentGeneration += 1
                attachmentDrafts.removeAll()
                pendingTurnDraftSnapshot = nil
            }
        }
    }
    var loading = false
    var error: String?

    var destination: MuseDestination {
        get {
            if let topSpace = morePath.last {
                return .space(topSpace)
            }
            switch selectedTab {
            case .chat: return .chat
            case .today: return .space(.today)
            case .workshop: return .space(.projects)
            }
        }
        set {
            switch newValue {
            case .chat:
                selectedTab = .chat
                morePath = []
            case .space(.today):
                selectedTab = .today
                morePath = []
            case let .space(kind):
                if morePath.last != kind {
                    morePath = [kind]
                }
            }
        }
    }

    func openSpace(_ kind: MuseSpaceKind) {
        destination = .space(kind)
        Task { await loadSpace(kind) }
    }

    func triggerAvatarCelebrate() {
        celebratingAvatar = true
        Task { [weak self] in
            try? await Task.sleep(for: .seconds(1.8))
            self?.celebratingAvatar = false
        }
    }

    func currentAvatarMood(focusActive: Bool) -> NijikaAvatarMood {
        if celebratingAvatar { return .celebrating }
        if running || liveTurn != nil { return .thinking }
        if runningTasks.contains(where: { !["done", "failed"].contains($0.state.lowercased()) }) || herSide?.her?.busy == true { return .working }
        if focusActive { return .focusing }
        let hour = Calendar.current.component(.hour, from: Date())
        if her?.online == false || hour >= 23 || hour < 5 {
            return .sleepy
        }
        return .idle
    }

    var palette: HakoniwaPalette {
        HakoniwaPalette(mode: appearanceMode)
    }

    func palette(for systemScheme: ColorScheme) -> HakoniwaPalette {
        HakoniwaPalette(mode: appearanceMode, systemScheme: systemScheme)
    }

    // MARK: - 壁纸、轻台面、日程与拍板
    var wallpaperImage: UIImage? {
        didSet {
            guard wallpaperImage !== oldValue else { return }
            wallpaperLook = WallpaperLook()
            guard let image = wallpaperImage else { return }
            Task {
                let look = await WallpaperLook.analyze(image)
                if wallpaperImage === image { wallpaperLook = look }
            }
        }
    }
    private(set) var wallpaperLook = WallpaperLook()
    var spaceDesk: SpaceDeskSnapshot?
    @ObservationIgnored private var deskReadGeneration = 0
    @ObservationIgnored private var deskRevocation = 0

    // 重连会换 client；令牌被拒时可能还未切到只读身份。不能只靠登出代次判定。
    struct DeskAccess: Equatable {
        let client: ObjectIdentifier?
        let token: String?
        let owner: Bool
        let epoch: Int
        let revocation: Int
    }

    var deskAccess: DeskAccess {
        DeskAccess(client: client.map(ObjectIdentifier.init), token: client?.sessionToken,
                   owner: owner, epoch: authEpoch, revocation: deskRevocation)
    }
    var companionPulse: CompanionPulse?
    @ObservationIgnored private var pulseGeneration = 0
    var decide: SpaceDecideSnapshot?

    // MARK: - 唯一主对话「虹夏」+ 次对话 (/api/chat/*)
    var her: HerPresence?
    var herSide: HerSideSnapshot?
    var unreadThreads = 0
    var pinnedThreads: [ChatThreadSummary] = []
    var threads: [ChatThreadSummary] = []
    var currentThread: ChatThreadSummary? {
        didSet {
            if oldValue?.id != currentThread?.id {
                hasLocalComposerText = false
                composerEditGeneration += 1
                if oldValue != nil, workingCreation != nil { closeChatWork() }
            }
            // 话题各有自己的文字草稿，主聊点选的拍板项或阅读选段不能随下一条旁聊发出。
            if oldValue?.id != currentThread?.id, pendingScope?.focusKind == "butler_item" || pendingScope?.focusKind == "book" {
                pendingScope = nil
            }
        }
    }
    var messages: [ChatMessage] = []
    var hasMoreMessages = false
    var earliestMessageID: Int?
    var loadingOlderMessages = false
    var liveTurn: ChatLiveState?
    var running = false
    private var submittingWidgets: [Int: String] = [:]
    var submittingWidgetID: String? { currentThread.flatMap { submittingWidgets[$0.id] } }
    var pendingFollowupThreadID: Int?
    var presentationThreadID: Int?
    @ObservationIgnored private var followupPollTask: Task<Void, Never>?
    private var attachmentUploads: [UUID: AttachmentTarget] = [:]
    var uploadingAttachment: Bool { attachmentUploads.values.contains(attachmentTarget) }
    var draft = "" {
        didSet {
            if draft != oldValue { composerEditGeneration += 1 }
            hasLocalComposerText = false
            let key = currentThread?.id ?? 0
            if draftsByThread[key] != draft {
                draftsByThread[key] = draft
            }
        }
    }
    var draftsByThread: [Int: String] = [:]
    // 与文字一样按当前话题隔离，只在本次登录的内存里保留。0 是尚未建立会话的编辑框。
    struct AttachmentTarget: Hashable {
        let thread: Int
        let generation: Int
        let session: UUID?
    }
    private var attachmentDrafts: [AttachmentTarget: [PendingAttachment]] = [:]
    @ObservationIgnored private var attachmentGeneration = 0
    @ObservationIgnored private var offlineAttachmentSession: UUID?
    var pendingAttachments: [PendingAttachment] {
        get { attachmentDrafts[attachmentTarget] ?? [] }
        set { attachmentDrafts[attachmentTarget] = newValue.isEmpty ? nil : newValue }
    }

    var attachmentTarget: AttachmentTarget {
        AttachmentTarget(thread: currentThread?.id ?? 0, generation: attachmentGeneration,
                         session: owner ? (client?.sessionID ?? offlineAttachmentSession) : nil)
    }

    func canAttach(to target: AttachmentTarget) -> Bool {
        !Task.isCancelled && owner && client != nil && attachmentGeneration == target.generation &&
            client?.sessionID == target.session
    }

    // 选择与加载可跨话题；进度只属于原稿，并发或旧登录结束不能撤销别次上传的忙态。
    func beginAttachmentUpload(to target: AttachmentTarget) -> UUID {
        let id = UUID()
        attachmentUploads[id] = target
        if target == attachmentTarget { noteNextDraftEdit() }
        return id
    }

    func endAttachmentUpload(_ id: UUID) { attachmentUploads[id] = nil }

    func addUploadedAttachment(_ file: PendingAttachment, to target: AttachmentTarget) {
        guard canAttach(to: target) else { return }
        attachmentDrafts[target, default: []].append(file)
    }
    var workingCreation: SanctuaryCreation?
    var pendingScope: ChatScopeContext? {
        didSet {
            if let item = workingCreation, pendingScope?.object != "slug:\(item.slug)" {
                visibleKitScopes[item.slug] = nil
                workingCreation = nil
            }
        }
    }
    @ObservationIgnored var visibleKitScopes: [String: ChatScopeContext] = [:]
    var sentTick = 0
    var tabReselectTick = 0
    @ObservationIgnored private var creatingThread = false
    var activeSanctuarySlug: String?
    var activeDeliverableID: Int?
    var activeT3FullWorkbench: T3ThreadJumpTarget?
    var t3QuickComposeRequest: T3QuickComposeRequest?
    var t3StartAttempt = T3StartAttempt()
    var t3SelectedEnvFilter: String = ""
    var highlightedDecisionID: String?
    var modalDismissTick: Int = 0
    var projectsSegment: ProjectsSegment = .projects
    var activeLightbox: HakoniwaLightboxItem?
    var activeChatSpacePeek: MuseSpaceKind?
    var actionNotice: String?
    var availableModels: [String] = []
    var defaultModel: String = ""
    var defaultModelMeta: ChatDefaultModelMeta?
    var loadingChatModels = false
    var chatModelsError: String?
    var selectedModel: String = UserDefaults.standard.string(forKey: "hakoniwa.chat.selectedModel.v1") ?? "" {
        didSet {
            UserDefaults.standard.set(selectedModel, forKey: "hakoniwa.chat.selectedModel.v1")
        }
    }
    var chatEffort: ChatEffortLevel = ChatEffortLevel(
        rawValue: UserDefaults.standard.string(forKey: "hakoniwa.chat.effort.v1") ?? ""
    ) ?? .auto {
        didSet {
            UserDefaults.standard.set(chatEffort.rawValue, forKey: "hakoniwa.chat.effort.v1")
        }
    }

    func displayName(forModel raw: String) -> String {
        if raw == defaultModel || raw.isEmpty {
            if let name = defaultModelMeta?.displayName, !name.isEmpty {
                return name
            }
            return raw.isEmpty ? "默认模型" : "默认 · \(raw)"
        }
        return raw
    }

    /// 现在实际会用的模型（没另选时就是默认）。
    var activeModelName: String {
        displayName(forModel: selectedModel.isEmpty ? defaultModel : selectedModel)
    }

    /// 顶栏名牌上的小尾巴：只有换了模型或思考挡位时才出现，默认状态什么都不加。
    var chatModelBadge: String? {
        var parts: [String] = []
        let picked = selectedModel
        if !picked.isEmpty && picked != defaultModel && !picked.hasPrefix("slot/") {
            let tail = picked.split(separator: "/").last.map(String.init) ?? picked
            let cleaned = tail.replacingOccurrences(of: "claude-", with: "")
            parts.append(cleaned.count > 13 ? String(cleaned.prefix(12)) + "…" : cleaned)
        }
        if chatEffort != .auto { parts.append(chatEffort.title) }
        return parts.isEmpty ? nil : parts.joined(separator: " ")
    }
    var archivedThreads: [ChatThreadSummary] = []
    var threadSearchResults: [ChatThreadSummary]?

    // MARK: - 轻空间数据缓存（Spaces）
    var observatory: ObservatorySnapshot?
    var calendarSnapshot: PanoramicCalendarResponse?
    @ObservationIgnored var calendarGeneration = 0
    var calendarMonth: String = String(HakoniwaModel.todayDateString().prefix(7))
    var calendarSelectedDate: String = HakoniwaModel.todayDateString()
    var dayPage: DayPageResponse?
    var dailyReview: DailyReviewResponse?
    var footprintsReview: FootprintsReviewResponse?
    var rhythmReview: RhythmReviewResponse?
    var reviewSessions: ReviewSessionsResponse?
    var reviewDate: String = HakoniwaModel.todayDateString()
    var reviewFootprintDays: Int = 1
    var mailbox: MailboxListResponse?
    var mailFilter: String = "useful"
    var mailAccount: String = ""
    var mailQuery: String = ""
    var sanctuaryCreations: [SanctuaryCreation] = []
    var atelierImages: [AtelierResultItem] = []
    var t3Overview: T3OverviewResponse?
    var t3Loading = false
    var t3Error: String?
    var t3CapabilitiesByEnv: [String: T3CapabilitiesResponse] = [:]
    var t3DraftsByThread: [T3ReplyDraft.Key: T3ReplyDraft] = [:]
    var t3DetailCache: [String: (detail: T3ThreadDetailResponse, finishedRunIDs: Set<String>)] = [:]
    var t3DetailCacheOrder: [String] = []
    var spaceLoading: Set<MuseSpaceKind> = []
    var spaceErrors: [MuseSpaceKind: String] = [:]

    func presentLightbox(image: UIImage, gifData: Data? = nil, title: String = "图片", sourcePath: String? = nil) {
        activeLightbox = HakoniwaLightboxItem(image: image, gifData: gifData, title: title, sourcePath: sourcePath)
    }
    private var deferMutationTick = 0
    @ObservationIgnored private var pendingDesktopPins: Set<String> = []

    @ObservationIgnored let deferStore: PhoneDeskDeferStore
    @ObservationIgnored let snapshotCache: LocalSnapshotCache
    @ObservationIgnored internal var client: LifeClient? {
        // 暂时断线仍可编辑原稿；只有同一次会话能在重连后取回。
        willSet { if newValue == nil { offlineAttachmentSession = client?.sessionID } }
    }
    @ObservationIgnored private var wallpaperCacheKey: String?
    @ObservationIgnored internal var streamTask: Task<Void, Never>?
    @ObservationIgnored internal var activeStreamToken: UUID?
    @ObservationIgnored internal var streamAlive = false
    @ObservationIgnored internal var pendingStopWanted = false
    @ObservationIgnored internal var threadLoadGen: Int = 0
    @ObservationIgnored private var latestReadGeneration: Int?
    @ObservationIgnored internal var authEpoch: Int = 0
    @ObservationIgnored internal var pendingTurnDraftSnapshot: (threadID: Int, text: String, attachments: [PendingAttachment], scope: ChatScopeContext?, edited: Bool, target: AttachmentTarget)?
    // 文字仍留在输入框，避免按键刷新整页。异步回执和快捷操作只需知道用户是否另起了一稿。
    @ObservationIgnored private(set) var hasLocalComposerText = false
    @ObservationIgnored private(set) var composerEditGeneration = 0

    func noteNextDraftEdit(editorText: String? = nil) {
        if let editorText {
            hasLocalComposerText = !editorText.isEmpty
            composerEditGeneration += 1
        }
        guard let id = currentThread?.id, pendingTurnDraftSnapshot?.threadID == id else { return }
        pendingTurnDraftSnapshot?.edited = true
    }
    @ObservationIgnored internal var optimisticUserMessageID: Int?
    @ObservationIgnored private let chatImageCache = NSCache<NSString, UIImage>()

    init(
        deferStore: PhoneDeskDeferStore = PhoneDeskDeferStore(),
        snapshotCache: LocalSnapshotCache = .shared,
        appearanceMode: HakoniwaAppearanceMode? = nil,
        appearanceDefaults: UserDefaults? = nil
    ) {
        self.deferStore = deferStore
        self.snapshotCache = snapshotCache
        let resolvedDefaults = appearanceDefaults
            ?? (appearanceMode != nil ? (UserDefaults(suiteName: "org.hakoniwa.hibi.ephemeral.\(UUID().uuidString)") ?? .standard) : .standard)
        self.appearanceDefaults = resolvedDefaults
        if let explicit = appearanceMode {
            self.appearanceMode = explicit
        } else if let saved = resolvedDefaults.string(forKey: Self.appearanceKey),
                  let parsed = HakoniwaAppearanceMode(rawValue: saved) {
            self.appearanceMode = parsed
        } else {
            self.appearanceMode = .system
        }
        chatImageCache.countLimit = 80
        chatImageCache.totalCostLimit = 48 * 1024 * 1024
    }

    /// 冷启动先秒出本地快照，避免打开先转圈等网络；无会话时不回填私密缓存。
    func hydrateFromCache(hasSession: Bool) {
        if spaceDesk == nil, var cached = snapshotCache.load(SpaceDeskSnapshot.self, for: "desk") {
            cached.fromSnapshot = true
            spaceDesk = cached
        }
        if companionPulse == nil, let cached = snapshotCache.load(CompanionPulse.self, for: "pulse") {
            companionPulse = cached.cached(hasSession: hasSession)
        }
        if wallpaperImage == nil, let raw = snapshotCache.loadData(for: "wallpaper"), let img = UIImage(data: raw) {
            wallpaperImage = img
        }
        guard hasSession else { return }
        owner = true
        if decide == nil, let cached = snapshotCache.load(SpaceDecideSnapshot.self, for: "decide") {
            decide = cached
        }
        if herSide == nil, let cached = snapshotCache.load(HerSideSnapshot.self, for: "side") {
            herSide = cached
        }
        if threads.isEmpty, pinnedThreads.isEmpty, let cached = snapshotCache.load(ChatThreadsResponse.self, for: "threads") {
            pinnedThreads = cached.pinned
            threads = cached.threads
        }
        if messages.isEmpty, let detail = snapshotCache.load(ChatThreadDetailResponse.self, for: "main_thread") {
            currentThread = detail.thread
            messages = detail.messages
            hasMoreMessages = detail.hasMore
            earliestMessageID = detail.earliestId ?? detail.messages.first?.id
        }
        if observatory == nil, let cached = snapshotCache.load(ObservatorySnapshot.self, for: "observatory") {
            observatory = cached
        }
        if mailbox == nil, let cached = snapshotCache.load(MailboxListResponse.self, for: "mailbox_default") {
            mailbox = cached
        }
        if calendarSnapshot == nil, var cached = snapshotCache.load(PanoramicCalendarResponse.self, for: "calendar_current"),
           cached.today == Self.todayDateString(), cached.month == calendarMonth,
           cached.selectedDate == calendarSelectedDate, cached.selectedDetail?.date == calendarSelectedDate {
            cached.fromSnapshot = true
            calendarSnapshot = cached
        }
        if sanctuaryCreations.isEmpty, let cached = snapshotCache.load([SanctuaryCreation].self, for: "sanctuary") {
            sanctuaryCreations = cached
        }
        if atelierImages.isEmpty, let cached = snapshotCache.load(AtelierResultsResponse.self, for: "atelier_results") {
            atelierImages = cached.images
        }
        if t3Overview == nil, let cached = snapshotCache.load(T3OverviewResponse.self, for: "t3_overview") {
            t3Overview = cached
        }
    }

    // MARK: - 计算属性

    var mainThread: ChatThreadSummary? {
        pinnedThreads.first(where: { $0.pin == "main" }) ?? pinnedThreads.first
    }

    var isInMainThread: Bool {
        guard let cur = currentThread else { return true }
        if cur.pin == "main" { return true }
        if let main = mainThread, cur.id == main.id { return true }
        return false
    }

    var sideThreads: [ChatThreadSummary] {
        let mainID = mainThread?.id
        return threads.filter { $0.id != mainID && $0.pin != "main" }
    }

    var desktopPinnedIDs: Set<String> {
        Set((spaceDesk?.desktopPins ?? []).map(\.id))
    }

    var deskVersion: Int {
        _ = deferMutationTick
        return spaceDesk?.version ?? 0
    }

    var visibleReasonNote: String? {
        guard let note = spaceDesk?.visibleReasonNote else { return nil }
        return deferStore.isDeferred(version: deskVersion, cardID: "reason") ? nil : note
    }

    var visibleLeadCompass: LeadCompass? {
        guard let c = spaceDesk?.manifest.leadCompass, !c.isPlaceholder else { return nil }
        guard PhoneDeskDeferStore.appliesToCard(c.id, payload: c.actionPayload, dossier: c.dossierSlug) else { return c }
        return desktopPinnedIDs.contains(c.id) || deferStore.isDeferred(version: deskVersion, cardID: c.id) ? nil : c
    }

    var visibleCuratedCards: [CuratedDeskCard] {
        let pinned = desktopPinnedIDs
        let deferred = deferStore.allTokens
        let version = deskVersion
        return (spaceDesk?.manifest.curatedCards ?? []).filter { card in
            !PhoneDeskDeferStore.appliesToCard(card.id, payload: card.actionPayload)
                || (!pinned.contains(card.id) && !deferred.contains(PhoneDeskDeferStore.token(version: version, cardID: card.id)))
        }
    }

    var visibleHandoffs: [DevHandoff] {
        var combined: [DevHandoff] = []
        var seen: Set<Int> = []
        for w in (spaceDesk?.manifest.workshopStrip?.items ?? []) + (spaceDesk?.awaitingHandoffs ?? []) {
            if seen.insert(w.deliverableId).inserted {
                combined.append(w)
            }
        }
        let pinned = desktopPinnedIDs
        return deferStore.filterHandoffs(combined, version: deskVersion)
            .filter { !pinned.contains($0.deskCardID) }
    }

    var nextSchedule: ScheduleBrief? {
        companionPulse?.upcomingSchedule.first
    }

    var actionableButlerItems: [DecideButlerItem] {
        guard owner else { return [] }
        let pinned = desktopPinnedIDs
        return (decide?.pending ?? []).filter { item in
            item.isActionableOnDecide
                && !pinned.contains("butler:\(item.id)")
                && !deferStore.isDeferred(version: deskVersion, cardID: "butler:\(item.id)")
        }
    }

    var actionableAskCards: [LoopAskCard] {
        guard owner else { return [] }
        let pinned = desktopPinnedIDs
        return (decide?.cards ?? []).filter { card in
            (card.state ?? "open") == "open"
                && (card.kind ?? "ask") == "ask"
                && !pinned.contains("ask:\(card.id)")
                && !deferStore.isDeferred(version: deskVersion, cardID: "ask:\(card.id)")
        }
    }

    var actionableDrafts: [OutboxDraft] {
        guard owner else { return [] }
        let pinned = desktopPinnedIDs
        return (decide?.drafts ?? []).filter { draft in
            !pinned.contains("draft:\(draft.id)")
                && !deferStore.isDeferred(version: deskVersion, cardID: "draft:\(draft.id)")
        }
    }

    var actionableMailTodos: [DecideMailTodoItem] {
        guard owner else { return [] }
        let pinned = desktopPinnedIDs
        return (decide?.mailTodo ?? []).filter { item in
            !pinned.contains("mail:\(item.id)")
                && !deferStore.isDeferred(version: deskVersion, cardID: "mail:\(item.id)")
        }
    }

    var actionablePromises: [DecidePromiseItem] {
        guard owner else { return [] }
        let pinned = desktopPinnedIDs
        return (decide?.promises ?? []).filter { item in
            item.direction != "对方答应的"
                && !pinned.contains("promise:\(item.id)")
                && !deferStore.isDeferred(version: deskVersion, cardID: "promise:\(item.id)")
        }
    }

    var actionablePortraits: [DecidePortraitItem] {
        guard owner else { return [] }
        let pinned = desktopPinnedIDs
        return (decide?.portrait ?? []).filter { item in
            !pinned.contains("portrait:\(item.id)")
                && !deferStore.isDeferred(version: deskVersion, cardID: "portrait:\(item.id)")
        }
    }

    var totalPendingDecisions: Int {
        actionableButlerItems.count
            + actionableAskCards.count
            + actionableDrafts.count
            + actionableMailTodos.count
            + actionablePromises.count
            + actionablePortraits.count
            + visibleHandoffs.count
    }

    var runningTasks: [ChatBackgroundTask] {
        (herSide?.tasks ?? []).filter { task in
            let st = task.state.lowercased()
            if task.kind == "t3_watch" {
                return !["deployed", "merged", "discarded", "cancelled"].contains(st)
            }
            return !["done", "deployed", "merged", "discarded", "cancelled", "failed"].contains(st)
        }
    }

    var activeBackgroundCount: Int {
        runningTasks.count + (herSide?.remembers.count ?? 0) + ((herSide?.her?.busy == true) ? 1 : 0)
    }

    var isCurrentThreadRunning: Bool {
        guard running else { return false }
        guard let turn = liveTurn else { return true }
        return currentThread?.id == turn.threadID || turn.threadID == 0
    }

    // MARK: - 连接与刷新

    /// 锁屏后台被手表 `sendMessage` 唤醒时无需等待 SwiftUI 界面加载，直接从钥匙串（AfterFirstUnlock 锁屏可读）就绪客户端与本人身份。
    func ensureConnectedForBackground(server: String, key: String) async {
        let sessionTok = Keychain.get("hk_session")
        if client == nil {
            hydrateFromCache(hasSession: !(sessionTok ?? "").isEmpty)
            client = try? LifeClient(server: server, key: key, sessionToken: sessionTok)
        } else if client?.sessionToken == nil, let tok = sessionTok, !tok.isEmpty {
            client?.sessionToken = tok
        }
        guard let client else { return }
        if !owner {
            if !(client.sessionToken ?? "").isEmpty {
                owner = true
            } else {
                guard await refreshIdentity(client) else { return }
            }
        }
        if owner, mainThread == nil, threads.isEmpty {
            await reloadChatMeta()
        }
    }

    /// 等待当前 SSE 回复流自然结束（或达到安全上限），确保后台保活租约在虹夏回完并推回手表后才释放。
    func waitForActiveTurnToSettle(timeoutSeconds: TimeInterval = 24) async {
        guard let task = streamTask else { return }
        await withTaskGroup(of: Void.self) { group in
            group.addTask {
                await task.value
            }
            group.addTask {
                try? await Task.sleep(for: .seconds(timeoutSeconds))
            }
            _ = await group.next()
            group.cancelAll()
        }
    }

    func connect(server: String, key: String) async {
        let sessionTok = Keychain.get("hk_session")
        hydrateFromCache(hasSession: !(sessionTok ?? "").isEmpty)
        SharedSpaceBridge.shared.saveCredentials(server: server, apiKey: key, sessionToken: sessionTok)
        do {
            client = try LifeClient(server: server, key: key, sessionToken: sessionTok)
            error = nil
        } catch {
            client = nil
            self.error = error.localizedDescription
            return
        }
        await refresh()
    }

    private func discardPulse() {
        pulseGeneration += 1
        companionPulse = nil
        snapshotCache.remove(for: "pulse")
    }

    // 冷启动、下拉刷新和二级空间共用一个更新入口，慢请求不能覆盖较新的订正。
    func refreshPulse(_ client: LifeClient, epoch: Int, asOwner: Bool) async {
        guard epoch == authEpoch, asOwner == owner, self.client === client else { return }
        let access = deskAccess
        pulseGeneration += 1
        let generation = pulseGeneration
        let result = await load { try await client.getWithRaw("api/space/companion_pulse", as: CompanionPulse.self, owner: asOwner) }
        guard access == deskAccess, generation == pulseGeneration else { return }
        switch result {
        case let .success(pair):
            companionPulse = pair.value
            snapshotCache.save(pair.raw, for: "pulse")
        case .failure(LifeFailure.http(401, _)), .failure(LifeFailure.http(403, _)):
            discardPulse()
        case .failure:
            companionPulse = (companionPulse ?? CompanionPulse()).cached(hasSession: asOwner)
        }
    }

    private func beginDeskRead() -> Int {
        deskReadGeneration += 1
        return deskReadGeneration
    }

    // GET 和 mark 共用一次主线程提交。冷启动恢复的须是同一份响应，不能只更新屏幕。
    private func installDesk(_ desk: SpaceDeskSnapshot, raw: Data) {
        deskReadGeneration += 1
        spaceDesk = desk
        if !snapshotCache.save(raw, for: "desk") {
            snapshotCache.remove(for: "desk")
        }
    }

    private func finishDeskRead(_ result: Result<(value: SpaceDeskSnapshot, raw: Data), Error>, read: Int) {
        guard read == deskReadGeneration else { return }
        switch result {
        case let .success(pair):
            installDesk(pair.value, raw: pair.raw)
        case .failure(LifeFailure.http(401, _)), .failure(LifeFailure.http(403, _)):
            // /desk 明确拒绝读取，旧本人请求也不能再向台面和小组件交付。不等同于整端登出。
            deskRevocation += 1
            spaceDesk = nil
            snapshotCache.remove(for: "desk")
            syncWidgetSnapshot()
        case .failure:
            break
        }
    }

    func refresh() async {
        guard let client, !loading else { return }
        loading = true
        defer { loading = false }
        let startEpoch = authEpoch
        guard await refreshIdentity(client), startEpoch == authEpoch, self.client === client else { return }
        let asOwner = owner
        let access = deskAccess
        let read = beginDeskRead()

        async let deskR = load { try await client.getWithRaw("api/space/desk", as: SpaceDeskSnapshot.self, owner: asOwner) }
        async let pulseR: Void = refreshPulse(client, epoch: startEpoch, asOwner: asOwner)
        async let wallR = load { try await client.get("api/space/wallpaper", as: SpaceWallpaperMeta.self, owner: asOwner) }

        let (deskRes, _, wallRes) = await (deskR, pulseR, wallR)
        guard access == deskAccess else { return }
        if read == deskReadGeneration {
            finishDeskRead(deskRes, read: read)
            switch deskRes {
            case .success: error = nil
            case let .failure(err):
                if spaceDesk == nil { error = err.localizedDescription }
            }
        }
        guard access == deskAccess else { return }

        if asOwner, owner {
            async let decideR = load { try await client.getWithRaw("api/space/decide", as: SpaceDecideSnapshot.self, owner: true) }
            async let herR = load { try await client.get("api/chat/her", as: HerPresence.self, owner: true) }
            async let unreadR = load { try await client.get("api/chat/unread", as: ChatUnread.self, owner: true) }
            async let threadsR = load { try await client.getWithRaw("api/chat/threads?limit=50&pins=1", as: ChatThreadsResponse.self, owner: true) }
            async let sideR = load { try await client.getWithRaw("api/chat/side", as: HerSideSnapshot.self, owner: true) }
            if case let .success(meta) = wallRes {
                Task { [weak self] in
                    await self?.resolveWallpaper(meta: meta, client: client, asOwner: asOwner)
                }
            }
            let (dRes, hRes, uRes, tRes, sRes) = await (decideR, herR, unreadR, threadsR, sideR)
            guard access == deskAccess else { return }
            if case let .success(pair) = dRes {
                decide = pair.value
                snapshotCache.save(pair.raw, for: "decide")
            }
            if case let .success(h) = hRes { her = h }
            if case let .success(u) = uRes { unreadThreads = u.threads }
            if case let .success(pair) = sRes {
                herSide = pair.value
                snapshotCache.save(pair.raw, for: "side")
            }
            if case let .success(pair) = tRes {
                pinnedThreads = pair.value.pinned
                threads = pair.value.threads
                snapshotCache.save(pair.raw, for: "threads")
                if chatTimelineVisible, currentThread == nil, let initial = mainThread ?? pair.value.threads.first {
                    await openThread(initial.id, quiet: true)
                }
            }
        } else {
            if case let .success(meta) = wallRes {
                Task { [weak self] in
                    await self?.resolveWallpaper(meta: meta, client: client, asOwner: asOwner)
                }
            }
            decide = nil
            her = nil
            herSide = nil
            unreadThreads = 0
        }
        guard access == deskAccess else { return }
        syncWidgetSnapshot()
    }

    func ensureChatThreadLoaded() async {
        guard owner else { return }
        if availableModels.isEmpty && !loadingChatModels {
            Task { await loadChatModels() }
        }
        guard currentThread == nil, let initial = mainThread ?? threads.first else { return }
        await openThread(initial.id, quiet: true)
    }

    private func resolveWallpaper(meta: SpaceWallpaperMeta, client: LifeClient, asOwner: Bool) async {
        if meta.present {
            let rawURL = (meta.url ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let path = rawURL.isEmpty ? "api/space/wallpaper/image" : rawURL
            let key = "wall:\(meta.updatedAt ?? path)"
            guard wallpaperCacheKey != key || wallpaperImage == nil else { return }
            if let raw = try? await client.getData(path, owner: asOwner), let img = UIImage(data: raw) {
                wallpaperCacheKey = key
                wallpaperImage = img
                snapshotCache.save(raw, for: "wallpaper")
                return
            }
        }
        if asOwner,
           let art = try? await client.get("api/music/song-art/settings", as: SongArtSettings.self, owner: true),
           let pinnedURL = art.pinned?.url, !pinnedURL.isEmpty {
            let key = "pinned:\(pinnedURL)"
            guard wallpaperCacheKey != key || wallpaperImage == nil else { return }
            if let raw = try? await client.getData(pinnedURL, owner: true), let img = UIImage(data: raw) {
                wallpaperCacheKey = key
                wallpaperImage = img
                snapshotCache.save(raw, for: "wallpaper")
                return
            }
        }
        wallpaperCacheKey = nil
        wallpaperImage = nil
    }

    // MARK: - 通行密钥鉴权

    func loginWithPasskey() async {
        guard let client else { error = LifeFailure.notConfigured.localizedDescription; return }
        do {
            let options = try await client.loginOptions()
            let credential = try await PasskeyLogin.assert(relyingParty: client.relyingParty, challenge: options.challenge)
            try await client.login(challengeID: options.id, credential: credential)
            if let token = client.sessionToken {
                Keychain.set(token, for: "hk_session")
                SharedSpaceBridge.shared.saveCredentials(server: client.server.absoluteString, apiKey: client.key, sessionToken: token)
            }
            error = nil
            await refresh()
            await loadChatModels()
        } catch {
            self.error = error.localizedDescription
        }
    }

    func logout() async {
        // 同步推进鉴权代次并立即清空全部私密状态，任何在途旧请求回包都无法再写回界面
        authEpoch += 1
        threadLoadGen += 1
        activeStreamToken = nil
        streamTask?.cancel()
        streamTask = nil
        streamAlive = false
        running = false
        liveTurn = nil
        submittingWidgets.removeAll()
        pendingTurnDraftSnapshot = nil
        optimisticUserMessageID = nil

        owner = false
        destination = .chat
        decide = nil
        her = nil
        herSide = nil
        spaceDesk = nil
        companionPulse = nil
        unreadThreads = 0
        threads = []
        pinnedThreads = []
        archivedThreads = []
        threadSearchResults = nil
        visibleKitScopes.removeAll()
        currentThread = nil
        messages = []
        hasMoreMessages = false
        earliestMessageID = nil
        draft = ""
        draftsByThread = [:]
        availableModels = []
        defaultModel = ""
        defaultModelMeta = nil
        chatModelsError = nil
        selectedModel = ""
        chatEffort = .auto
        pendingAttachments = []
        pendingScope = nil
        activeSanctuarySlug = nil
        activeDeliverableID = nil
        activeT3FullWorkbench = nil
        t3QuickComposeRequest = nil
        t3SelectedEnvFilter = ""
        highlightedDecisionID = nil
        activeLightbox = nil
        activeChatSpacePeek = nil
        observatory = nil
        t3Overview = nil
        t3StartAttempt = T3StartAttempt()
        t3DetailCache = [:]
        t3DetailCacheOrder = []
        t3DraftsByThread = [:]
        t3Loading = false
        t3Error = nil
        calendarSnapshot = nil
        dayPage = nil
        dailyReview = nil
        footprintsReview = nil
        rhythmReview = nil
        reviewSessions = nil
        mailbox = nil
        sanctuaryCreations = []
        atelierImages = []
        spaceLoading = []
        spaceErrors = [:]
        chatImageCache.removeAllObjects()
        snapshotCache.clearAll()
        stagePath = []

        if let client { try? await client.postVoid("api/auth/logout", json: [:], owner: true) }
        client?.sessionToken = nil
        Keychain.set("", for: "hk_session")
        if let client {
            SharedSpaceBridge.shared.saveCredentials(server: client.server.absoluteString, apiKey: client.key, sessionToken: nil)
        }
        await refresh()
    }

    // MARK: - 拍板与桌面接力

    func deferCardOnPhone(_ cardID: String, kind: String = "card", title: String = "") {
        guard owner, client != nil else {
            deferStore.deferOnPhone(version: deskVersion, cardID: cardID)
            deferMutationTick &+= 1
            syncWidgetSnapshot()
            return
        }
        let access = deskAccess
        Task { [weak self] in
            guard let self, self.deskAccess == access else { return }
            await self.setDesktopPin(cardID, pinned: true, kind: kind, title: title)
        }
    }

    // 联网只认 /defer-desktop 的确认。留回不是整版台面的 hide，拿回也不完成原事项。
    func setDesktopPin(_ id: String, pinned: Bool, kind: String = "", title: String = "") async {
        guard requireOwner(), let client else { return }
        guard pendingDesktopPins.insert(id).inserted else { return }
        defer { pendingDesktopPins.remove(id) }
        let access = deskAccess
        let read = deskReadGeneration
        let original = spaceDesk
        var payload: [String: Any] = ["item_id": id, "pinned": pinned, "device": "iphone"]
        if pinned { payload["kind"] = kind; payload["title"] = title }
        do {
            let raw = try await client.postData("api/space/desk/defer-desktop", json: payload, owner: true, accept: "application/json").data
            guard access == deskAccess else { return }
            if let original, spaceDesk?.sameEdition(as: original) != true { return }
            let env = try LifeJSON.decode(DesktopPinsEnvelope.self, from: raw)
            guard env.ok == true, let pins = env.desktopPins, pins.contains(where: { $0.id == id }) == pinned
            else { throw LifeFailure.decode }
            if !pinned {
                // 兼容旧客户端已写在本机的暂缓记录。
                deferStore.takeBack(version: deskVersion, cardID: id)
                deferMutationTick &+= 1
            }
            // 不用另一笔写入前的清单盖住它；反过来，确认前启动的旧读也不能撤销这次写入。
            guard read == deskReadGeneration, spaceDesk != nil else {
                await refreshDecideAndDesk()
                return
            }
            deskReadGeneration += 1
            spaceDesk?.desktopPins = pins
            // 不把恢复的旧台面伪装成已刷新。只替换同一份缓存内的置顶清单。
            if let data = snapshotCache.loadData(for: "desk"),
               let stored = try? LifeJSON.decode(SpaceDeskSnapshot.self, from: data),
               spaceDesk?.sameEdition(as: stored) == true,
               var desk = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let reply = try? JSONSerialization.jsonObject(with: raw) as? [String: Any] {
                desk["desktop_pins"] = reply["desktop_pins"]
                if !snapshotCache.save(try JSONSerialization.data(withJSONObject: desk), for: "desk") {
                    snapshotCache.remove(for: "desk")
                }
            }
            syncWidgetSnapshot()
            showNotice(pinned ? "已留到电脑" : "已拿回手机处理")
            if !pinned { await refreshDecideAndDesk() }
        } catch {
            guard access == deskAccess, read == deskReadGeneration else { return }
            self.error = (pinned ? "留回电脑同步失败：" : "拿回手机处理失败：") + error.localizedDescription
            showNotice(pinned ? "未能留到电脑" : "未能拿回手机")
        }
    }

    @discardableResult
    func markDeskCardDone(_ cardID: String, shown: SpaceDeskSnapshot? = nil) async -> Bool {
        guard requireOwner(), let client, let original = shown ?? spaceDesk,
              let selected = original.manifest.curatedCards.first(where: { $0.id == cardID }) else { return false }
        // 自动台面的同版同号卡也能换对象。只对比按下的那张，不拿后来收到的凭据代签。
        func stillShowing(_ desk: SpaceDeskSnapshot?) -> Bool {
            guard let desk, desk.sameEdition(as: original) else { return false }
            return desk.manifest.curatedCards.contains { $0.id == cardID && $0.markToken == selected.markToken }
        }
        guard stillShowing(spaceDesk) else { return false }
        let access = deskAccess
        var body: [String: Any] = [
            "card_id": cardID, "verdict": "done", "expected_version": original.version,
            "expected_updated_at": (original.updatedAt as Any?) ?? NSNull()
        ]
        if let token = selected.markToken { body["expected_mark_token"] = token }

        func recheck(accepted: Bool) async {
            let read = beginDeskRead()
            let result = await load {
                try await client.getWithRaw("api/space/desk", as: SpaceDeskSnapshot.self, owner: true, revalidate: true)
            }
            guard access == deskAccess, read == deskReadGeneration else { return }
            finishDeskRead(result, read: read)
            guard access == deskAccess else { return }
            switch result {
            case .success:
                error = accepted ? nil : "未标为完成，请核对当前台面。"
                syncWidgetSnapshot()
            case let .failure(failure):
                let outcome = accepted ? "已标为完成" : "未标为完成"
                error = "\(outcome)，刷新台面失败：\(failure.localizedDescription)"
            }
        }
        do {
            let raw = try await client.postData("api/space/desk/mark", json: body, owner: true, accept: "application/json").data
            guard access == deskAccess else { return false }
            guard let snap = try? LifeJSON.decode(SpaceDeskSnapshot.self, from: raw) else { throw LifeFailure.decode }
            guard let current = spaceDesk, stillShowing(current) else { return true }
            guard !stillShowing(snap) else { throw LifeFailure.decode }
            // 另一张卡在途中更新时，若回包不是当前台面去掉已点项，不拿旧整页覆盖新内容。
            if current != original {
                var expected = current
                expected.manifest.curatedCards.removeAll { $0.id == cardID }
                expected.fromSnapshot = false
                if expected != snap {
                    await recheck(accepted: true)
                    return true
                }
            }
            installDesk(snap, raw: raw)
            error = nil
            syncWidgetSnapshot()
            return true
        } catch LifeFailure.http(409, _) {
            guard access == deskAccess, stillShowing(spaceDesk) else { return false }
            await recheck(accepted: false)
            return false
        } catch {
            guard access == deskAccess else { return false }
            self.error = error.localizedDescription
            return false
        }
    }

    func decideButlerItem(_ id: Int, decision: String) async {
        guard requireOwner(), let client else { return }
        do {
            try await client.postVoid("api/butler/items/\(id)/decide", json: ["decision": decision], owner: true)
            error = nil
            await refreshDecideAndDesk()
        } catch {
            self.error = error.localizedDescription
        }
    }

    func replyButlerItem(_ id: Int, answer: String) async {
        let trimmed = answer.trimmingCharacters(in: .whitespacesAndNewlines)
        guard requireOwner(), !trimmed.isEmpty, let client else { return }
        do {
            try await client.postVoid("api/butler/items/\(id)/reply", json: ["answer": trimmed], owner: true)
            error = nil
            await refreshDecideAndDesk()
        } catch {
            self.error = error.localizedDescription
        }
    }

    func undoButlerItem(_ id: Int) async {
        guard requireOwner(), let client else { return }
        do {
            try await client.postVoid("api/butler/items/\(id)/undo", json: [:], owner: true)
            error = nil
            if let tid = currentThread?.id {
                await openThread(tid, quiet: true)
            }
            await refreshDecideAndDesk()
        } catch {
            self.error = error.localizedDescription
        }
    }

    func answerLoopCard(_ id: Int, choice: Int) async {
        guard requireOwner(), let client else { return }
        do {
            try await client.postVoid("api/cards/\(id)/answer", json: ["choice": choice], owner: true)
            error = nil
            await refreshDecideAndDesk()
        } catch {
            self.error = error.localizedDescription
        }
    }

    @discardableResult
    func sendOutboxDraft(_ id: Int) async -> Bool {
        guard requireOwner(), let client else { return false }
        do {
            try await client.postVoid("api/mailbox/outbox/\(id)/send", json: [:], owner: true)
            error = nil
            await refreshDecideAndDesk()
            return true
        } catch {
            self.error = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func cancelOutboxDraft(_ id: Int) async -> Bool {
        guard requireOwner(), let client else { return false }
        do {
            try await client.postVoid("api/mailbox/outbox/\(id)/cancel", json: [:], owner: true)
            error = nil
            await refreshDecideAndDesk()
            return true
        } catch {
            self.error = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func mergeDeliverable(_ id: Int) async -> Bool {
        guard requireOwner(), let client else { return false }
        do {
            try await client.postVoid("api/dev/deliverables/\(id)/merge", json: [:], owner: true)
            error = nil
            spaceErrors[.projects] = nil
            await refreshDecideAndDesk()
            return true
        } catch {
            self.error = error.localizedDescription
            spaceErrors[.projects] = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func reviseDeliverable(_ id: Int, feedback: String) async -> Bool {
        let trimmed = feedback.trimmingCharacters(in: .whitespacesAndNewlines)
        guard requireOwner(), !trimmed.isEmpty, let client else { return false }
        do {
            try await client.postVoid("api/dev/deliverables/\(id)/revise", json: ["feedback": trimmed], owner: true)
            error = nil
            spaceErrors[.projects] = nil
            await refreshDecideAndDesk()
            return true
        } catch {
            self.error = error.localizedDescription
            spaceErrors[.projects] = error.localizedDescription
            return false
        }
    }

    internal func refreshDecideAndDesk() async {
        guard let client else { return }
        let access = deskAccess
        let read = beginDeskRead()
        let asOwner = owner
        let result = await load { try await client.getWithRaw("api/space/desk", as: SpaceDeskSnapshot.self, owner: asOwner) }
        guard access == deskAccess else { return }
        finishDeskRead(result, read: read)
        guard access == deskAccess else { return }
        if asOwner {
            if let pair = try? await client.getWithRaw("api/space/decide", as: SpaceDecideSnapshot.self, owner: true) {
                guard access == deskAccess else { return }
                decide = pair.value
                snapshotCache.save(pair.raw, for: "decide")
            }
            guard access == deskAccess else { return }
            if let pair = try? await client.getWithRaw("api/chat/side", as: HerSideSnapshot.self, owner: true) {
                guard access == deskAccess else { return }
                herSide = pair.value
                snapshotCache.save(pair.raw, for: "side")
            }
        }
        guard access == deskAccess else { return }
        syncWidgetSnapshot()
    }

    var deskWidgetSnapshot: SharedDeskWidgetSnapshot {
        let sched = nextSchedule
        return SharedDeskWidgetSnapshot(
            reasonNote: visibleReasonNote ?? spaceDesk?.visibleReasonNote,
            pendingCount: owner ? totalPendingDecisions : visibleHandoffs.count,
            nextScheduleTitle: sched?.title,
            nextScheduleStartAt: sched?.startAt,
            nextScheduleEndAt: sched?.endAt,
            nextScheduleAllDay: sched?.allDay ?? false,
            calendarNote: companionPulse == nil ? "日程尚未刷新" : companionPulse?.widgetCalendarNote,
            nextScheduleLocation: sched?.location,
            herLine: her?.line,
            updatedAt: Date()
        )
    }

    func syncWidgetSnapshot() {
        let snap = deskWidgetSnapshot
        let pendingTotal = snap.pendingCount
        SharedSpaceBridge.shared.saveDeskSnapshot(snap)
        let lastAssistantMsg = messages.last(where: { $0.role == "assistant" && !$0.plainText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty })
        let lastAssistantReply = lastAssistantMsg?.plainText.trimmingCharacters(in: .whitespacesAndNewlines)
        let latestHer = (lastAssistantReply?.isEmpty == false ? lastAssistantReply : nil)
            ?? snap.reasonNote
            ?? snap.herLine
        let replyID = lastAssistantMsg.map { "msg-\($0.id)" }
        let watchFocus: WatchFocusSnapshot? = {
            guard let active = ADHDSessionStore.shared.primarySession else { return nil }
            let targetDate: Date? = ADHDSessionStore.parseISODate(active.target_at)
                ?? active.remaining_sec.map { Date().addingTimeInterval(TimeInterval($0)) }
            guard let targetDate, targetDate > Date() else { return nil }
            return WatchFocusSnapshot(
                sessionId: active.session_id,
                kind: active.kind,
                title: active.title.isEmpty ? "专注进行中" : active.title,
                targetAt: targetDate.timeIntervalSince1970
            )
        }()
        let watchDecision: WatchDecisionCard? = {
            if let paySplit = PendingApplePaySplit.loadFresh() {
                return paySplit.card
            }
            if let b = actionableButlerItems.first {
                return WatchDecisionCard(
                    id: String(b.id),
                    kind: "butler",
                    title: b.title,
                    detail: [b.did, b.why, b.detail].compactMap { $0 }.first(where: { !$0.isEmpty }) ?? "",
                    confirmLabel: b.allOptions.first(where: { $0.recommended == true })?.label
                        ?? (b.isQuestion ? b.allOptions.first?.label : nil)
                        ?? "确认"
                )
            }
            // 发信与交付合并需在手机查看完整上下文，不发到腕上。
            return nil
        }()
        onWatchSummaryReady?(latestHer, replyID, WatchSchedule.from(snap), watchFocus, watchDecision, WeatherBriefService.shared.latest)
        if owner {
            ActionableNotificationManager.shared.reconcileDeliveredNotifications(
                activeDecisionIDs: Set(actionableButlerItems.map { String($0.id) }),
                totalPendingCount: pendingTotal
            )
        }
    }

    func deferDecisionByNotification(id: String) {
        deferCardOnPhone("butler:\(id)", kind: "butler")
    }

    var latestWatchSensor: WatchSensorSnapshot?
    @ObservationIgnored var onWatchSummaryReady: ((_ herReply: String?, _ replyID: String?, _ schedule: WatchSchedule?, _ focus: WatchFocusSnapshot?, _ topDecision: WatchDecisionCard?, _ weather: WatchWeatherSnapshot?) -> Void)?

    /// 接收手表或快捷指令直发：直接进唯一主对话「虹夏」（支持普通对讲 / 日语急救 / 查记忆）。
    func sendQuickNoteFromWatch(_ text: String, source: String = "manual_talk", sensorSummary: String? = nil) async {
        let cleaned = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty else { return }
        let sensor = (sensorSummary?.isEmpty == false ? sensorSummary : latestWatchSensor?.compactSummary) ?? ""
        let (tag, body): (String, String) = {
            switch source {
            case "jp_rescue":
                return ("日语急救", "【日语急救｜请只给最地道自然的 1-2 句日语和假名读音，适合手表直接读出来，不要长篇解释】\n\(cleaned)")
            case "memory_lookup":
                return ("查箱庭记忆", "【查箱庭记忆｜请结合最近 24h 录音、邮件、日程与账本，用 1-2 句话直接给结论】\n\(cleaned)")
            case "raise_to_speak":
                return ("手表抬腕口述", cleaned)
            default:
                return ("手表对讲", cleaned)
            }
        }()
        let fullText: String = {
            if !sensor.isEmpty && source != "jp_rescue" {
                return "\(body)\n（\(tag)｜\(sensor)）"
            }
            return source == "raise_to_speak" ? "\(body)\n（\(tag)）" : body
        }()
        if running {
            if hasDeskDecisionDraft {
                // 手表自带这句话；沿用普通插话，不借用手机的事项、草稿或附件。
                _ = await submitSteer(fullText, for: liveTurn)
            } else {
                draft = fullText
                await steerTurn()
            }
            return
        }
        let access = deskAccess
        await openMainThread()
        guard access == deskAccess, isInMainThread else { return }
        let scope = ChatScopeContext(area: "watch_voice", object: source, label: tag)
        await sendInThread(watchNote: (fullText, scope))
    }

    /// 判断手表拍板命中的 butler 条目应走问答回复还是普通提案采纳。
    func resolveWatchButlerAction(id: Int) -> WatchButlerResolution {
        if let item = decide?.pending.first(where: { $0.id == id }), item.isQuestion {
            return .reply(answer: item.recommendedAnswerText)
        }
        return .decide(decision: "accept")
    }

    /// 处理手表 1 秒拍板动作（常规确认/留电脑，以及 Apple Pay 个人花销/煤炉代购 2 选 1 分账）并立即刷新手表状态。
    func handleWatchDecisionAction(kind: String, id: String, approve: Bool) async {
        if kind == "apple_pay" {
            let current = PendingApplePaySplit.take(id: id)
            syncWidgetSnapshot()
            guard let split = current else { return }
            let merchant = split.merchant
            let amt = split.amount
            let cur = split.currency
            let amtPart = amt.isEmpty ? "" : " \(cur == "JPY" ? "¥" : cur)\(amt)"
            let bucket = approve ? "个人日常花销" : "煤炉/代购业务（运费或采购）"
            await sendQuickNoteFromWatch("刚在 \(merchant) 刷的\(amtPart) 这笔 Apple Pay 记到【\(bucket)】账本里。", source: "manual_talk")
            return
        }
        if !approve {
            deferCardOnPhone("\(kind):\(id)", kind: kind)
            syncWidgetSnapshot()
            return
        }
        switch kind {
        case "butler":
            if let intID = Int(id) {
                if decide == nil {
                    await refreshDecideAndDesk()
                }
                switch resolveWatchButlerAction(id: intID) {
                case let .reply(answer):
                    await replyButlerItem(intID, answer: answer)
                case let .decide(decision):
                    await decideButlerItem(intID, decision: decision)
                }
            }
        default:
            break
        }
        syncWidgetSnapshot()
    }

    // MARK: - 通知与外部深链唯一收口

    func dismissAllModals() {
        activeSanctuarySlug = nil
        activeDeliverableID = nil
        activeT3FullWorkbench = nil
        t3QuickComposeRequest = nil
        activeChatSpacePeek = nil
        activeLightbox = nil
        modalDismissTick &+= 1
    }

    static func normalizeDecisionHighlightID(_ raw: String?) -> String? {
        let clean = (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return nil }
        if clean.hasPrefix("ws:") {
            return "handoff:" + clean.dropFirst(3)
        }
        if clean.contains(":") {
            return clean
        }
        return "butler:\(clean)"
    }

    func openDecisionFromNotification(id: String) {
        dismissAllModals()
        highlightedDecisionID = Self.normalizeDecisionHighlightID(id)
        stagePath = []
        selectedTab = .today
    }

    /// 统一解析外部 URL 与系统通知点击深链：先收起所有模态层与抽屉，再精准路由并记录待拍板高亮项。
    @discardableResult
    func handleDeepLink(_ url: URL) -> Bool {
        let host = (url.host ?? "").lowercased()
        if handleT3DeepLink(url) {
            return true
        }
        let comps = URLComponents(url: url, resolvingAgainstBaseURL: false)
        let qItems = comps?.queryItems ?? []

        if host == "desk" {
            dismissAllModals()
            let itemParam = qItems.first(where: { ["item", "decision", "decision_id", "id"].contains($0.name) })?.value
            highlightedDecisionID = Self.normalizeDecisionHighlightID(itemParam)
            stagePath = []
            selectedTab = .today
            return true
        }
        if host == "chat" {
            dismissAllModals()
            stagePath = []
            selectedTab = .chat
            if let rawTid = qItems.first(where: { $0.name == "thread" || $0.name == "thread_id" })?.value,
               let tid = Int(rawTid), tid > 0 {
                Task { await self.openThread(tid) }
            }
            return true
        }
        let standaloneSchemes: [String: String] = [
            "books": "shuxi",
            "cinema": "hkcinema",
            "gallery": "hkgallery",
            "music": "yinqi",
        ]
        let pathParts = url.path.split(separator: "/").map(String.init)
        let forwardedConsumer: String? = {
            if standaloneSchemes[host] != nil { return host }
            if host == "space", let first = pathParts.first?.lowercased(), standaloneSchemes[first] != nil {
                return first
            }
            return nil
        }()
        if let consumer = forwardedConsumer, let targetScheme = standaloneSchemes[consumer] {
            dismissAllModals()
            if NSClassFromString("XCTestCase") == nil {
                var forward = URLComponents(url: url, resolvingAgainstBaseURL: false)
                forward?.scheme = targetScheme
                if host == "space" {
                    let rest = Array(pathParts.dropFirst())
                    if consumer == "books" {
                        forward?.host = "books"
                        forward?.path = rest.isEmpty ? "" : "/" + rest.joined(separator: "/")
                    } else {
                        forward?.host = rest.first ?? ""
                        forward?.path = rest.count > 1 ? "/" + rest.dropFirst().joined(separator: "/") : ""
                    }
                } else if consumer != "books" {
                    forward?.host = pathParts.first ?? ""
                    forward?.path = pathParts.count > 1 ? "/" + pathParts.dropFirst().joined(separator: "/") : ""
                }
                if let target = forward?.url {
                    UIApplication.shared.open(target)
                }
            }
            return true
        }
        if let kind = MuseSpaceKind(rawValue: host) {
            dismissAllModals()
            if kind == .today {
                let itemParam = qItems.first(where: { ["item", "decision", "decision_id", "id"].contains($0.name) })?.value
                highlightedDecisionID = Self.normalizeDecisionHighlightID(itemParam)
            }
            openSpace(kind)
            return true
        }
        if let route = SharedSpaceBridge.parseRoute(from: url) {
            dismissAllModals()
            stagePath = []
            switch route {
            case .desk:
                let itemParam = qItems.first(where: { ["item", "decision", "decision_id", "id"].contains($0.name) })?.value
                highlightedDecisionID = Self.normalizeDecisionHighlightID(itemParam)
                selectedTab = .today
            case .chat:
                selectedTab = .chat
                if let rawTid = qItems.first(where: { $0.name == "thread" || $0.name == "thread_id" })?.value,
                   let tid = Int(rawTid), tid > 0 {
                    Task { await self.openThread(tid) }
                }
            }
            return true
        }
        return false
    }

    // MARK: - 唯一主对话 + 次对话 (/api/chat/*)

    func reloadChatMeta() async {
        guard owner, let client else { return }
        let epoch = authEpoch
        async let herR = load { try await client.get("api/chat/her", as: HerPresence.self, owner: true) }
        async let unreadR = load { try await client.get("api/chat/unread", as: ChatUnread.self, owner: true) }
        async let threadsR = load { try await client.getWithRaw("api/chat/threads?limit=50&pins=1", as: ChatThreadsResponse.self, owner: true) }
        async let sideR = load { try await client.getWithRaw("api/chat/side", as: HerSideSnapshot.self, owner: true) }
        let (h, u, t, s) = await (herR, unreadR, threadsR, sideR)
        guard epoch == authEpoch, owner else { return }
        if case let .success(val) = h { her = val }
        if case let .success(val) = u { unreadThreads = val.threads }
        if case let .success(pair) = s {
            herSide = pair.value
            snapshotCache.save(pair.raw, for: "side")
        }
        if case let .success(pair) = t {
            pinnedThreads = pair.value.pinned
            threads = pair.value.threads
            snapshotCache.save(pair.raw, for: "threads")
        }
    }

    func openMainThread(loadMessagesInBackground: Bool = false, inReader: Bool = false) async {
        if !inReader { destination = .chat }
        let cachedMain = loadMessagesInBackground && currentThread?.pin == "main" ? currentThread : nil
        if let main = mainThread ?? cachedMain {
            if currentThread?.id != main.id || messages.isEmpty {
                await openThread(main.id, quiet: true, loadMessagesInBackground: loadMessagesInBackground)
            }
        } else {
            await reloadChatMeta()
            if let main = mainThread ?? threads.first {
                await openThread(main.id, quiet: true, loadMessagesInBackground: loadMessagesInBackground)
            }
        }
    }

    @discardableResult
    func openThread(_ threadID: Int, quiet: Bool = false, loadMessagesInBackground: Bool = false) async -> Bool {
        // 用户显式点开话题时统一切回对话页并清空二级推入栈，避免关了抽屉/搜索弹窗人还困在原页
        if !quiet {
            selectedTab = .chat
            stagePath = []
        }
        // 点击后立即落定目标会话与该会话独立草稿，避免离线或等待网络返回期间发错/写错会话
        threadLoadGen += 1
        let gen = threadLoadGen
        let switching = (currentThread?.id != threadID)
        if switching {
            visibleKitScopes.removeAll()
            if pendingScope?.kitSnapshot != nil { pendingScope = nil }
            let summary = pinnedThreads.first(where: { $0.id == threadID })
                ?? threads.first(where: { $0.id == threadID })
                ?? archivedThreads.first(where: { $0.id == threadID })
                ?? ChatThreadSummary(id: threadID, title: "")
            currentThread = summary
            messages = []
            hasMoreMessages = false
            earliestMessageID = nil
            draft = draftsByThread[threadID] ?? ""
        }
        if loadMessagesInBackground {
            Task { await loadSelectedThread(threadID, generation: gen, quiet: quiet) }
            return false
        }
        return await loadSelectedThread(threadID, generation: gen, quiet: quiet)
    }

    private func loadSelectedThread(_ threadID: Int, generation gen: Int, quiet: Bool) async -> Bool {
        guard gen == threadLoadGen, owner, let client else { return false }
        latestReadGeneration = gen
        defer { if latestReadGeneration == gen { latestReadGeneration = nil } }
        let widgetBeingChecked = running ? nil : submittingWidgets[threadID]
        do {
            let pair = try await client.getWithRaw("api/chat/threads/\(threadID)?limit=80", as: ChatThreadDetailResponse.self, owner: true)
            let detail = pair.value
            guard gen == threadLoadGen, owner, detail.thread.id == threadID else { return false }
            currentThread = detail.thread
            applyLatestChatPage(detail)
            if let widgetBeingChecked, !running, submittingWidgets[threadID] == widgetBeingChecked {
                submittingWidgets[threadID] = nil
            }
            pendingFollowupThreadID = detail.pendingFollowup ? threadID : nil
            if detail.pendingFollowup {
                startFollowupPoll(for: threadID)
            }
            if detail.thread.pin == "main" || detail.thread.id == mainThread?.id {
                snapshotCache.save(pair.raw, for: "main_thread")
            }
            if let idx = threads.firstIndex(where: { $0.id == threadID }) { threads[idx] = detail.thread }
            if let idx = pinnedThreads.firstIndex(where: { $0.id == threadID }) { pinnedThreads[idx] = detail.thread }
            let unread = try? await client.get("api/chat/unread", as: ChatUnread.self, owner: true)
            // 等未读数时，前台重读可能已确认终态，不能再用旧详情续流。
            guard gen == threadLoadGen, owner, currentThread?.id == threadID else { return false }
            if let unread { unreadThreads = unread.threads }
            if let last = detail.messages.last, last.role == "assistant", last.status == "streaming", !running {
                consumeStream(
                    client.streamChat("api/chat/messages/\(last.id)/events?after=0", method: "GET", json: nil, owner: true),
                    initialThreadID: threadID,
                    initialAssistantID: last.id
                )
            }
            return true
        } catch {
            if gen == threadLoadGen, !quiet { self.error = error.localizedDescription }
            return false
        }
    }

    // 读最新段会清除服务端未读。被保活的非当前标签不应替用户读消息。
    var chatTimelineVisible: Bool {
        return selectedTab == .chat && stagePath.isEmpty && activeLightbox == nil && activeChatSpacePeek == nil
    }

    // 只在页首能接回已翻阅的历史时保留前段。断档则用服务端游标重新翻页。
    @discardableResult
    func applyLatestChatPage(_ detail: ChatThreadDetailResponse) -> Bool {
        guard detail.thread.id == currentThread?.id else { return false }
        presentationThreadID = detail.presentationPending ? detail.thread.id : nil
        let page = detail.messages
        if detail.hasMore, messages.count > page.count, let first = page.first,
           let offset = messages.firstIndex(where: { $0.id == first.id }), offset > 0 {
            guard !messages[offset...].elementsEqual(page) else { return false }
            messages.replaceSubrange(offset..., with: page)
            return true
        }
        let earliest = detail.earliestId ?? page.first?.id
        guard messages != page || hasMoreMessages != detail.hasMore || earliestMessageID != earliest else { return false }
        messages = page
        hasMoreMessages = detail.hasMore
        earliestMessageID = earliest
        return true
    }

    func loadOlderMessages() async {
        guard owner, let client, let tid = currentThread?.id, let beforeID = earliestMessageID, hasMoreMessages, !loadingOlderMessages else {
            return
        }
        let gen = threadLoadGen
        loadingOlderMessages = true
        defer { loadingOlderMessages = false }
        do {
            let older = try await client.get("api/chat/threads/\(tid)?limit=80&before_id=\(beforeID)", as: ChatThreadDetailResponse.self, owner: true)
            // 仅在仍处于同一会话时插入历史，杜绝串会话污染
            guard gen == threadLoadGen, currentThread?.id == tid, older.thread.id == tid,
                  earliestMessageID == beforeID else { return }
            let existing = Set(messages.map(\.id))
            let prepend = older.messages.filter { !existing.contains($0.id) }
            messages.insert(contentsOf: prepend, at: 0)
            hasMoreMessages = older.hasMore
            earliestMessageID = older.earliestId ?? messages.first?.id
        } catch {
            guard gen == threadLoadGen, currentThread?.id == tid else { return }
            self.error = error.localizedDescription
        }
    }

    func startNewThread() async {
        guard requireOwner(), !creatingThread, let client else { return }
        creatingThread = true
        defer { creatingThread = false }
        destination = .chat
        threadLoadGen += 1
        let gen = threadLoadGen
        do {
            let env = try await client.post("api/chat/threads", json: [:], as: ChatThreadEnvelope.self, owner: true)
            guard gen == threadLoadGen, owner else { return }
            currentThread = env.thread
            messages = []
            hasMoreMessages = false
            earliestMessageID = nil
            draft = draftsByThread[env.thread.id] ?? ""
            threads.insert(env.thread, at: 0)
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    func renameThread(_ threadID: Int, title: String) async {
        guard requireOwner(), let client else { return }
        do {
            let env = try await client.patch("api/chat/threads/\(threadID)", json: ["title": title], as: ChatThreadEnvelope.self, owner: true)
            if currentThread?.id == threadID { currentThread = env.thread }
            if let idx = threads.firstIndex(where: { $0.id == threadID }) { threads[idx] = env.thread }
        } catch {
            self.error = error.localizedDescription
        }
    }

    func archiveThread(_ threadID: Int) async {
        guard requireOwner(), let client else { return }
        do {
            _ = try await client.patch("api/chat/threads/\(threadID)", json: ["archived": true], as: ChatThreadEnvelope.self, owner: true)
            threads.removeAll { $0.id == threadID }
            if currentThread?.id == threadID {
                if let main = mainThread ?? threads.first {
                    await openThread(main.id, quiet: true)
                } else {
                    currentThread = nil
                    messages = []
                }
            }
        } catch {
            self.error = error.localizedDescription
        }
    }

    @discardableResult
    func attachImageData(_ rawData: Data, filename: String = "photo.jpg", addToDraft: Bool = true,
                         to selection: AttachmentTarget? = nil) async -> PendingAttachment? {
        let target = selection ?? attachmentTarget
        guard canAttach(to: target), let client else { return nil }
        let upload = beginAttachmentUpload(to: target)
        defer { endAttachmentUpload(upload) }
        let prepared: (jpeg: Data, display: UIImage, thumb: UIImage)? = await Task.detached(priority: .userInitiated) {
            guard let original = UIImage(data: rawData) else { return nil }
            let display = Self.resizeImage(original, maxDimension: 1600)
            let jpeg = display.jpegData(compressionQuality: 0.82) ?? rawData
            let thumb = Self.resizeImage(display, maxDimension: 160)
            return (jpeg, display, thumb)
        }.value
        guard let prepared, canAttach(to: target) else { return nil }
        let safeName = (filename.hasSuffix(".jpg") || filename.hasSuffix(".jpeg")) ? filename : "photo.jpg"
        let encoded = safeName.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? "photo.jpg"
        do {
            let uploaded = try await client.uploadBinary("api/chat/files?name=\(encoded)", data: prepared.jpeg, mime: "image/jpeg", owner: true)
            guard canAttach(to: target) else { return nil }
            let cost = Int(prepared.display.size.width * prepared.display.size.height * prepared.display.scale * prepared.display.scale * 4)
            chatImageCache.setObject(prepared.display, forKey: uploaded.id as NSString, cost: max(1, cost))
            let file = PendingAttachment(id: uploaded.id, name: uploaded.name, thumbnail: prepared.thumb,
                                         isImage: true, mime: uploaded.mime ?? "image/jpeg")
            if addToDraft { addUploadedAttachment(file, to: target) }
            if attachmentTarget == target { error = nil }
            return file
        } catch {
            guard canAttach(to: target) else { return nil }
            if attachmentTarget == target { self.error = error.localizedDescription }
            else { showNotice("另一话题的图片未能上传") }
            return nil
        }
    }

    func removePendingAttachment(_ id: String) {
        pendingAttachments.removeAll { $0.id == id }
    }

    func fetchChatImage(_ fileID: String) async -> UIImage? {
        await loadAnyOwnImage("api/chat/files/\(fileID)")
    }

    private static let knownOwnHosts: Set<String> = ["hakoniwa.example.com", "hakoniwa.example.com"]

    /// 校验并归一化箱庭自有 API 路径（拒绝 `..` 目录穿越与第三方域名，兼容箱庭主旧双域名，防止隐私请求外泄）。
    func normalizeOwnAPIPath(_ raw: String) -> String? {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, !trimmed.contains("..") else { return nil }
        if trimmed.hasPrefix("/api/") {
            return String(trimmed.dropFirst())
        }
        if trimmed.hasPrefix("api/") {
            return trimmed
        }
        if let url = URL(string: trimmed),
           let host = url.host?.lowercased(),
           (host == client?.server.host?.lowercased() || Self.knownOwnHosts.contains(host)),
           url.path.hasPrefix("/api/") {
            var out = String(url.path.dropFirst())
            if let q = url.query, !q.isEmpty { out += "?\(q)" }
            return out
        }
        return nil
    }

    func fetchOwnMedia(_ rawPath: String) async -> (data: Data, mime: String)? {
        guard let apiPath = normalizeOwnAPIPath(rawPath), let client else { return nil }
        let epoch = authEpoch, token = client.sessionToken, asOwner = owner
        let result = try? await client.getMedia(apiPath, owner: asOwner, revalidate: true)
        guard !Task.isCancelled, epoch == authEpoch, self.client === client,
              token == client.sessionToken, asOwner == owner else { return nil }
        return result
    }

    func needsAttachmentCheck(_ rawPath: String) -> Bool {
        guard let path = normalizeOwnAPIPath(rawPath) else { return false }
        return path.hasPrefix("api/chat/files/") || path.hasPrefix("api/atelier/images/")
    }

    func authenticatedMediaStreamTarget(_ rawPath: String) -> (url: URL, headers: [String: String])? {
        guard let apiPath = normalizeOwnAPIPath(rawPath), let client else { return nil }
        return try? client.authenticatedMediaTarget(apiPath, owner: owner)
    }

    func cachedOwnImage(_ rawPath: String) -> UIImage? {
        if client != nil, needsAttachmentCheck(rawPath) { return nil }
        if let hit = chatImageCache.object(forKey: rawPath as NSString) { return hit }
        if let norm = normalizeOwnAPIPath(rawPath), let hit = chatImageCache.object(forKey: norm as NSString) {
            return hit
        }
        return nil
    }

    func seedCachedOwnImage(_ image: UIImage, forPath rawPath: String) {
        let cost = max(1, Int(image.size.width * image.size.height * image.scale * image.scale * 4))
        chatImageCache.setObject(image, forKey: rawPath as NSString, cost: cost)
        if let norm = normalizeOwnAPIPath(rawPath) {
            chatImageCache.setObject(image, forKey: norm as NSString, cost: cost)
        }
    }

    func decodeAndCacheImage(data: Data, cacheKey: String) async -> UIImage? {
        if let hit = cachedOwnImage(cacheKey) { return hit }
        let epoch = authEpoch
        let decoded: UIImage? = await Task.detached(priority: .userInitiated) {
            guard let img = UIImage(data: data) else { return nil }
            return Self.resizeImage(img, maxDimension: 1800)
        }.value
        guard !Task.isCancelled, epoch == authEpoch, let img = decoded else { return nil }
        if !needsAttachmentCheck(cacheKey) { seedCachedOwnImage(img, forPath: cacheKey) }
        return img
    }

    func loadAnyOwnImage(_ rawPath: String) async -> UIImage? {
        if let cached = cachedOwnImage(rawPath) { return cached }
        if rawPath.lowercased().hasPrefix("data:image/") {
            if let comma = rawPath.firstIndex(of: ",") {
                let meta = rawPath[..<comma].lowercased()
                let payload = String(rawPath[rawPath.index(after: comma)...])
                if meta.contains(";base64"), let data = Data(base64Encoded: payload) {
                    return await decodeAndCacheImage(data: data, cacheKey: rawPath)
                }
            }
            return nil
        }
        guard let media = await fetchOwnMedia(rawPath) else { return nil }
        return await decodeAndCacheImage(data: media.data, cacheKey: rawPath)
    }

    func sendMessageOrSteer() async {
        if isCurrentThreadRunning {
            await steerTurn()
            return
        }
        await sendInThread()
    }

    func sendInThread() async {
        await sendInThread(watchNote: nil)
    }

    private func sendInThread(watchNote: (text: String, scope: ChatScopeContext)?) async {
        // 手表口述是独立输入，既不读取也不清空手机编辑器里的材料。
        let text = (watchNote?.text ?? draft).trimmingCharacters(in: .whitespacesAndNewlines)
        let attachmentKey = attachmentTarget
        let attachmentsSnapshot = watchNote == nil ? pendingAttachments : []
        let fileIDs = attachmentsSnapshot.map(\.id)
        guard requireOwner(), (!text.isEmpty || !fileIDs.isEmpty), !isCurrentThreadRunning, let client else { return }
        // 若另一条旧话题还在前台拉流，断开旧 UI 监听但不中止服务端执行，让当前新话题立刻发出
        if running {
            activeStreamToken = nil
            streamTask?.cancel()
            streamTask = nil
            streamAlive = false
            running = false
            liveTurn = nil
            pendingTurnDraftSnapshot = nil
        }
        if currentThread == nil {
            if let main = mainThread {
                currentThread = main
            } else {
                await startNewThread()
            }
        }
        guard let tid = currentThread?.id else { return }
        let visibleSlugs = Set(messages.flatMap { $0.pageSlugs.map(\.slug) })
        let scope = watchNote?.scope ?? pendingScope ?? (visibleSlugs.count == 1 ? visibleSlugs.first.flatMap { visibleKitScopes[$0] } : nil)
        // 保留带话题归属的待发送快照：若服务端首个事件前即失败，恢复回原话题不串台
        pendingTurnDraftSnapshot = (threadID: tid, text: text, attachments: attachmentsSnapshot, scope: scope, edited: false, target: attachmentTarget)
        if watchNote == nil {
            draft = ""
            draftsByThread[tid] = ""
            attachmentDrafts[attachmentKey] = nil
            if scope?.kitSnapshot == nil && workingCreation == nil { pendingScope = nil }
        }
        // 乐观上屏用户气泡 + 即刻进入「在听…」态，消除点发送后的空白等待感
        let tempID = -max(1, Int(Date().timeIntervalSince1970 * 1000))
        optimisticUserMessageID = tempID
        var optimisticParts: [ChatPart] = []
        if !text.isEmpty {
            optimisticParts.append(ChatPart(type: "text", text: text))
        }
        for att in attachmentsSnapshot {
            optimisticParts.append(ChatPart(type: att.isImage ? "image" : "file", fileId: att.id, name: att.name, mime: att.mime))
        }
        let optimisticMsg = ChatMessage(
            id: tempID,
            role: "user",
            parts: optimisticParts,
            status: "done",
            createdAt: ISO8601DateFormatter().string(from: Date())
        )
        messages.append(optimisticMsg)
        liveTurn = ChatLiveState(assistantID: 0, threadID: tid, status: "在听…")
        let lastAssistantID = messages.last(where: { $0.role == "assistant" && $0.status == "done" })?.id
        var body: [String: Any] = ["text": text, "file_ids": fileIDs]
        body["parent_id"] = lastAssistantID ?? NSNull()
        if !selectedModel.isEmpty {
            body["model"] = selectedModel
        }
        if let eff = chatEffort.apiValue {
            body["effort"] = eff
        }
        if let scope {
            body["scope"] = ["area": scope.area, "object": scope.object]
            if scope.focusSubtitle != nil || scope.focusSummary != nil || scope.focusKind != nil {
                body["focus"] = [
                    "kind": scope.focusKind ?? scope.area,
                    "id": scope.object,
                    "title": scope.label,
                    "subtitle": scope.focusSubtitle ?? "",
                    "summary": scope.focusSummary ?? "",
                ]
            }
            if let data = scope.kitSnapshot, let snapshot = try? JSONSerialization.jsonObject(with: data) {
                body["kit_snapshot"] = snapshot
            }
        }
        error = nil
        consumeStream(
            client.streamChat("api/chat/threads/\(tid)/messages", method: "POST", json: body, owner: true),
            initialThreadID: tid,
            initialAssistantID: nil
        )
    }

    func regenerateMessage(_ messageID: Int) async {
        guard requireOwner(), !running, let client, let tid = currentThread?.id else { return }
        error = nil
        var body: [String: Any] = [:]
        if !selectedModel.isEmpty { body["model"] = selectedModel }
        if let eff = chatEffort.apiValue { body["effort"] = eff }
        consumeStream(
            client.streamChat("api/chat/messages/\(messageID)/regenerate", method: "POST", json: body, owner: true),
            initialThreadID: tid,
            initialAssistantID: messageID
        )
    }

    func submitChatWidget(messageID: Int, widgetID: String, body: [String: Any]) {
        guard requireOwner(), !running, let client, let tid = currentThread?.id else { return }
        guard submittingWidgets[tid] == nil else {
            error = "请先刷新对话，核对上次提交的结果"
            return
        }
        var body = body
        body["widget_id"] = widgetID
        error = nil
        submittingWidgets[tid] = "\(messageID):\(widgetID)"
        consumeStream(
            client.streamChat("api/chat/messages/\(messageID)/widget", method: "POST", json: body, owner: true),
            initialThreadID: tid,
            initialAssistantID: nil, refreshWidget: true
        )
    }

    func performChatWidgetAction(messageID: Int, widgetID: String, reopen: Bool = false, reconcile: Bool = false) async {
        guard requireOwner(), !running, let client, let tid = currentThread?.id else { return }
        guard reopen || reconcile else { return }
        struct WidgetActionResp: Decodable {
            var ok: Bool?
            var state: String?
            var detail: String?
            var error: String?
        }
        let body: [String: Any] = [
            "widget_id": widgetID,
            reopen ? "reopen" : "reconcile": true,
        ]
        error = nil
        submittingWidgets[tid] = "\(messageID):\(widgetID)"
        defer {
            if submittingWidgets[tid] == "\(messageID):\(widgetID)" {
                submittingWidgets[tid] = nil
            }
        }
        do {
            let res = try await client.post(
                "api/chat/messages/\(messageID)/widget",
                json: body,
                as: WidgetActionResp.self,
                owner: true
            )
            if let detail = res.detail, !detail.isEmpty, res.ok == false {
                error = detail
            }
        } catch {
            self.error = error.localizedDescription
        }
        _ = await openThread(tid, quiet: true)
        await reloadChatMeta()
        await refreshDecideAndDesk()
    }

    func stopTurn() {
        let aid = liveTurn?.assistantID
        let tid = liveTurn?.threadID
        let c = client
        guard let aid, aid > 0, let c else {
            if running, c != nil {
                // 服务端 start 尚未到达：记住用户要停，等 start 拿到 assistantID 后立即发 /stop，绝不只断本地流留后台空转
                pendingStopWanted = true
                return
            }
            pendingStopWanted = false
            activeStreamToken = nil
            streamTask?.cancel()
            streamAlive = false
            running = false
            liveTurn = nil
            return
        }
        let stoppingToken = activeStreamToken
        pendingStopWanted = false
        Task { [weak self] in
            do {
                try await c.postVoid("api/chat/messages/\(aid)/stop", json: [:], owner: true)
            } catch {
                // 没收到确认，不能把仍在执行的流当成已停，也不能让旧回执打断新一轮。
                guard let self, self.activeStreamToken == stoppingToken, self.liveTurn?.assistantID == aid,
                      self.currentThread?.id == tid else { return }
                self.error = "还没确认停下：\(error.localizedDescription)"
                return
            }
            guard let self, self.activeStreamToken == stoppingToken, self.liveTurn?.assistantID == aid else { return }
            self.activeStreamToken = nil
            self.streamTask?.cancel()
            self.streamAlive = false
            self.running = false
            self.liveTurn = nil
            if let tid, self.currentThread?.id == tid {
                await self.openThread(tid, quiet: true)
            }
        }
    }

    var hasDeskDecisionDraft: Bool { pendingScope?.focusKind == "butler_item" }

    @discardableResult
    func steerTurn(_ submitted: String? = nil, for target: ChatLiveState? = nil) async -> Bool {
        // 插话只有正文，不承载新事项的身份；也不能证明当前轮就是用户刚点的事项。
        guard !hasDeskDecisionDraft else {
            showNotice("请等这轮回复结束后再发，或移除事项后插话")
            return false
        }
        return await submitSteer(submitted, for: target)
    }

    private func submitSteer(_ submitted: String?, for target: ChatLiveState?) async -> Bool {
        let original = submitted ?? draft
        let text = original.trimmingCharacters(in: .whitespacesAndNewlines)
        guard owner, !text.isEmpty, let turn = liveTurn, turn.assistantID > 0,
              currentThread?.id == turn.threadID, let client,
              target == nil || (target?.assistantID == turn.assistantID && target?.threadID == turn.threadID) else { return false }
        let epoch = authEpoch
        struct Receipt: Decodable { let steers: [String] }
        do {
            let receipt = try await client.post("api/chat/messages/\(turn.assistantID)/steer",
                                                json: ["text": text], as: Receipt.self, owner: true)
            guard owner, authEpoch == epoch else { return true }
            if submitted == nil, draftsByThread[turn.threadID] == original {
                if currentThread?.id != turn.threadID {
                    draftsByThread[turn.threadID] = ""
                } else if liveTurn == nil || liveTurn?.assistantID == turn.assistantID {
                    draft = ""
                }
            }
            guard liveTurn?.assistantID == turn.assistantID else { return true }
            // SSE 可能先带回此次插话，甚至更多；回执只补齐缺少的部分。
            if receipt.steers.count > (liveTurn?.steers.count ?? 0) {
                liveTurn?.steers = receipt.steers
            }
            if currentThread?.id == turn.threadID {
                sentTick += 1
                error = nil
            }
            return true
        } catch {
            if owner, authEpoch == epoch, currentThread?.id == turn.threadID,
               liveTurn == nil || liveTurn?.assistantID == turn.assistantID {
                self.error = error.localizedDescription
            }
            return false
        }
    }

    func handleAppBecameActive() async {
        if let turn = liveTurn, turn.assistantID > 0, !streamAlive, let client, owner {
            consumeStream(
                client.streamChat("api/chat/messages/\(turn.assistantID)/events?after=\(turn.lastSeq)", method: "GET", json: nil, owner: true),
                initialThreadID: turn.threadID,
                initialAssistantID: turn.assistantID
            )
        }
        await refresh()
        if owner, chatTimelineVisible, !running, let tid = currentThread?.id {
            await openThread(tid, quiet: true)
        }
    }

    internal func consumeStream(
        _ stream: AsyncThrowingStream<ChatSSEFrame, Error>,
        initialThreadID: Int?,
        initialAssistantID: Int?,
        retryCount: Int = 0, refreshWidget: Bool = false
    ) {
        // 新流开始前挂起的同会话详情可能晚于 done 到达；也不能挡住收尾对账。
        if initialThreadID == currentThread?.id, latestReadGeneration == threadLoadGen {
            threadLoadGen += 1
        }
        let token = UUID()
        activeStreamToken = token
        pendingStopWanted = false
        streamTask?.cancel()
        running = true
        streamAlive = true
        if let aid = initialAssistantID, let tid = initialThreadID, liveTurn == nil {
            liveTurn = ChatLiveState(assistantID: aid, threadID: tid)
        }
        streamTask = Task { [weak self] in
            guard let self else { return }
            var settled = false
            var receivedStart = (initialAssistantID != nil)
            do {
                for try await frame in stream {
                    if Task.isCancelled || self.activeStreamToken != token { return }
                    if case .start = frame { receivedStart = true }
                    settled = self.applyFrame(frame) || settled
                }
            } catch {
                if Task.isCancelled || self.activeStreamToken != token { return }
                var suppressEditorRetry = false
                if !receivedStart, let snap = self.pendingTurnDraftSnapshot, snap.target.session == self.attachmentTarget.session {
                    // 首个事件前失败：移除未确认的乐观气泡，并严格按原话题恢复草稿
                    if let optID = self.optimisticUserMessageID {
                        self.messages.removeAll { $0.id == optID }
                        self.optimisticUserMessageID = nil
                    }
                    let sameThread = self.currentThread?.id == snap.threadID
                    let newerDraft = snap.edited || !self.draft.isEmpty || !self.pendingAttachments.isEmpty
                    if snap.scope?.area == "watch_voice", !sameThread || self.pendingScope != nil || newerDraft {
                        // “重发”操作使用的是当前编辑器，不得把未发手机稿当成失败的手表消息。
                        suppressEditorRetry = true
                        self.showNotice("手表这句话未确认送达，手机草稿已保留")
                    } else if sameThread && (newerDraft || (self.pendingScope != nil && self.pendingScope != snap.scope)) {
                        suppressEditorRetry = true
                        self.showNotice("上一条未确认送达，保留了新草稿，未重发")
                    } else if sameThread {
                        self.draft = snap.text
                        self.pendingAttachments = snap.attachments
                        self.pendingScope = snap.scope
                    } else {
                        // 当前输入框不属于这次失败，不能在这里提供「重发」或把旧附件并入新稿。
                        suppressEditorRetry = true
                        if !snap.edited, self.draftsByThread[snap.threadID, default: ""].isEmpty,
                           self.attachmentDrafts[snap.target] == nil {
                            self.draftsByThread[snap.threadID] = snap.text
                            if !snap.attachments.isEmpty { self.attachmentDrafts[snap.target] = snap.attachments }
                            self.showNotice("另一话题未确认送达，已恢复原稿，未重发")
                        } else {
                            self.showNotice("另一话题未确认送达，保留了新草稿，旧消息未重发")
                        }
                    }
                    self.pendingTurnDraftSnapshot = nil
                }
                if let turn = self.liveTurn, turn.assistantID > 0, (error as? URLError) != nil {
                    self.streamAlive = false
                    if retryCount < 2, let client = self.client, self.owner {
                        try? await Task.sleep(for: .seconds(Double(retryCount + 1) * 1.5))
                        guard !Task.isCancelled, self.activeStreamToken == token else { return }
                        self.consumeStream(
                            client.streamChat("api/chat/messages/\(turn.assistantID)/events?after=\(turn.lastSeq)", method: "GET", json: nil, owner: true),
                            initialThreadID: turn.threadID,
                            initialAssistantID: turn.assistantID,
                            retryCount: retryCount + 1, refreshWidget: refreshWidget
                        )
                        return
                    }
                    self.error = "网络中断，这一轮未能自动续接"
                    settled = true
                } else {
                    if !suppressEditorRetry { self.error = error.localizedDescription }
                    settled = true
                }
            }
            guard self.activeStreamToken == token else { return }
            self.streamAlive = false
            self.pendingTurnDraftSnapshot = nil
            // 即使 SSE 正常结束但缺少 done/error，也按会话对账并释放 running，杜绝永久卡在「正在回复」
            let finishedTID = self.liveTurn?.threadID ?? initialThreadID
            self.running = false
            self.liveTurn = nil
            if !settled || refreshWidget, let tid = finishedTID, self.currentThread?.id == tid {
                let refreshed = await self.openThread(tid, quiet: true)
                if refreshWidget, !refreshed, self.activeStreamToken == token, self.currentThread?.id == tid {
                    self.error = "暂时无法核对提交结果，请刷新对话或到工坊查看"
                }
            } else {
                await self.pollActiveThreadSilently(settledThreadID: finishedTID)
            }
            await self.reloadChatMeta()
            await self.refreshDecideAndDesk()
        }
    }

    func pollActiveThreadSilently(settledThreadID: Int? = nil) async {
        guard owner, chatTimelineVisible, !running, let client, let tid = currentThread?.id,
              latestReadGeneration != threadLoadGen else { return }
        let gen = threadLoadGen
        latestReadGeneration = gen
        defer { if latestReadGeneration == gen { latestReadGeneration = nil } }
        do {
            let pair = try await client.getWithRaw("api/chat/threads/\(tid)?limit=80", as: ChatThreadDetailResponse.self, owner: true)
            guard gen == threadLoadGen, owner, !running, currentThread?.id == tid, pair.value.thread.id == tid else { return }
            let detail = pair.value
            // done 已把整页更新到屏幕时，收尾读取仍需更新冷启动缓存；仅尾页相同不算。
            let changed = applyLatestChatPage(detail)
            if changed || (settledThreadID == tid && detail.messages == messages),
               detail.thread.pin == "main" || detail.thread.id == mainThread?.id {
                snapshotCache.save(pair.raw, for: "main_thread")
            }
            let nextPending: Int? = detail.pendingFollowup ? tid : nil
            if pendingFollowupThreadID != nextPending {
                pendingFollowupThreadID = nextPending
                if detail.pendingFollowup {
                    startFollowupPoll(for: tid)
                }
            }
        } catch {
            // 静默轮询遇瞬断不覆盖已有消息与错误横幅
        }
    }

    private func startFollowupPoll(for threadID: Int) {
        followupPollTask?.cancel()
        followupPollTask = Task { [weak self] in
            for _ in 0..<40 {
                try? await Task.sleep(for: .seconds(2.5))
                guard !Task.isCancelled, let self, self.owner, self.currentThread?.id == threadID else { return }
                if !self.running {
                    await self.pollActiveThreadSilently()
                }
                if self.pendingFollowupThreadID != threadID {
                    await self.reloadChatMeta()
                    return
                }
            }
        }
    }

    internal func applyFrame(_ frame: ChatSSEFrame) -> Bool {
        switch frame {
        case let .start(seq, payload):
            // 服务端已确认受理，此刻才清空待恢复快照并触发成功触觉
            pendingTurnDraftSnapshot = nil
            sentTick += 1
            if !threads.contains(where: { $0.id == payload.thread.id }) && payload.thread.pin == nil {
                threads.insert(payload.thread, at: 0)
            }
            // 绝不因旧流晚到 start 而强行抢回当前屏幕或清空用户已切去的新会话
            if currentThread == nil {
                currentThread = payload.thread
            }
            if currentThread?.id == payload.thread.id {
                currentThread = payload.thread
                if let u = payload.user {
                    if let optID = optimisticUserMessageID, let idx = messages.firstIndex(where: { $0.id == optID }) {
                        messages[idx] = u
                        optimisticUserMessageID = nil
                    } else if !messages.contains(where: { $0.id == u.id }) {
                        messages.append(u)
                    }
                }
            } else {
                optimisticUserMessageID = nil
            }
            let previousStatus = liveTurn?.status ?? "在听…"
            liveTurn = ChatLiveState(
                assistantID: payload.assistant.id,
                threadID: payload.thread.id,
                status: previousStatus,
                lastSeq: seq ?? 0
            )
            if pendingStopWanted {
                pendingStopWanted = false
                stopTurn()
            }
            return false

        case let .nijika(seq, snap):
            // 先取出值类型副本在栈上一次性改完再赋回：既根治 @Observable _modify 独占期重入 getter 崩溃，又把每帧 8 次观察广播压成 1 次
            var nextTurn = liveTurn ?? ChatLiveState(assistantID: snap.messageId, threadID: currentThread?.id ?? 0)
            if let seq {
                nextTurn.lastSeq = max(nextTurn.lastSeq, seq)
            }
            nextTurn.thinking = snap.thinking
            nextTurn.said = snap.said
            nextTurn.beats = snap.beats
            nextTurn.status = snap.status
            nextTurn.text = snap.text
            nextTurn.steps = snap.steps
            nextTurn.steers = snap.steers
            liveTurn = nextTurn
            return false

        case let .done(_, message):
            let targetTID = message.threadId ?? liveTurn?.threadID
            if targetTID == nil || currentThread?.id == targetTID {
                upsertMessage(message)
            }
            // 同帧原子清掉 liveTurn，避免完成瞬间出现双气泡闪跳
            liveTurn = nil
            syncWidgetSnapshot()
            return true

        case let .error(_, message, detail):
            let targetTID = message?.threadId ?? liveTurn?.threadID
            if let message, (targetTID == nil || currentThread?.id == targetTID) {
                upsertMessage(message)
            }
            liveTurn = nil
            self.error = detail ?? message?.error ?? "这一轮没接通"
            return true

        case let .title(seq, threadID, title):
            if let seq, var nextTurn = liveTurn {
                nextTurn.lastSeq = max(nextTurn.lastSeq, seq)
                liveTurn = nextTurn
            }
            if var cur = currentThread, cur.id == threadID {
                cur.title = title
                currentThread = cur
            }
            if let idx = threads.firstIndex(where: { $0.id == threadID }) {
                var item = threads[idx]
                item.title = title
                threads[idx] = item
            }
            return false
        }
    }

    private func upsertMessage(_ msg: ChatMessage) {
        if let idx = messages.firstIndex(where: { $0.id == msg.id }) {
            messages[idx] = msg
        } else {
            messages.append(msg)
        }
    }

    // MARK: - 透传与内部工具

    func fetchData(_ path: String) async throws -> Data {
        guard let client else { throw LifeFailure.notConfigured }
        return try await client.getData(path, owner: owner)
    }

    func fetch<T: Decodable>(_ path: String, as type: T.Type) async throws -> T {
        guard let client else { throw LifeFailure.notConfigured }
        return try await client.get(path, as: type, owner: owner)
    }

    internal func requireOwner() -> Bool {
        if owner { return true }
        error = LifeFailure.http(403, "需要本人登录").localizedDescription
        return false
    }

    private func refreshIdentity(_ client: LifeClient) async -> Bool {
        guard self.client === client else { return false }
        if client.sessionToken != nil {
            let access = deskAccess
            do {
                let me = try await client.get("api/me", as: Me.self, owner: true)
                guard access == deskAccess else { return false }
                if me.isOwner {
                    owner = true
                    return true
                }
            } catch let LifeFailure.http(code, _) where code == 401 || code == 403 {
                guard access == deskAccess else { return false }
            } catch {
                return access == deskAccess
            }
            // 本人会话已被明确拒绝，不能等只读探测成功才降级。
            owner = false
            client.sessionToken = nil
            Keychain.set("", for: "hk_session")
            SharedSpaceBridge.shared.saveCredentials(server: client.server.absoluteString, apiKey: client.key, sessionToken: nil)
            discardPulse()
        }
        let access = deskAccess
        let me = try? await client.get("api/me", as: Me.self, owner: false)
        guard access == deskAccess else { return false }
        if let me { owner = me.isOwner }
        return true
    }

    internal func load<T>(_ work: () async throws -> T) async -> Result<T, Error> {
        do { return .success(try await work()) } catch { return .failure(error) }
    }

    nonisolated static func todayDateString(from date: Date = Date()) -> String {
        let fmt = DateFormatter()
        fmt.calendar = Calendar(identifier: .gregorian)
        fmt.locale = Locale(identifier: "en_US_POSIX")
        fmt.dateFormat = "yyyy-MM-dd"
        return fmt.string(from: date)
    }

    private nonisolated static func resizeImage(_ image: UIImage, maxDimension: CGFloat) -> UIImage {
        let size = image.size
        let longest = max(size.width, size.height)
        guard longest > maxDimension, longest > 0 else { return image }
        let ratio = maxDimension / longest
        let target = CGSize(width: round(size.width * ratio), height: round(size.height * ratio))
        let format = UIGraphicsImageRendererFormat.default()
        format.scale = 1
        return UIGraphicsImageRenderer(size: target, format: format).image { _ in
            image.draw(in: CGRect(origin: .zero, size: target))
        }
    }
}
