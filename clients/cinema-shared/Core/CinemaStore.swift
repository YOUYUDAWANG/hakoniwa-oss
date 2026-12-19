#if os(macOS)
import AppKit
#elseif os(iOS)
import UIKit
#endif
import Foundation
import Observation
import os

enum CinemaSection: Hashable {
    case continueWatching
    case library(CinemaLibraryView)
    case discover
    case schedule
    case ingest
}

struct CinemaNijikaContext: Equatable {
    var itemID: String
    var title: String
    var subtitle: String
    var summary: String
    var prefill: String
}

struct CinemaToast: Identifiable {
    let id = UUID()
    let message: String
    let isError: Bool
    let actionLabel: String?
    let action: (@MainActor () -> Void)?
}

enum CinemaSortField: String, CaseIterable, Identifiable {
    case added
    case rating
    case year
    case name
    case random

    var id: String { rawValue }
    var label: String {
        switch self {
        case .added: return "入库时间"
        case .rating: return "评分"
        case .year: return "上映日期"
        case .name: return "片名"
        case .random: return "随便看"
        }
    }

    var supportsDirection: Bool { self != .random }
    var defaultAscending: Bool { self == .name }
}

enum CinemaSortOption: String, CaseIterable, Identifiable {
    case added = "added"
    case addedAsc = "added_asc"
    case rating = "rating"
    case ratingAsc = "rating_asc"
    case year = "year"
    case yearAsc = "year_asc"
    case name = "name"
    case nameDesc = "name_desc"
    case random = "random"

    var id: String { rawValue }

    var field: CinemaSortField {
        switch self {
        case .added, .addedAsc: return .added
        case .rating, .ratingAsc: return .rating
        case .year, .yearAsc: return .year
        case .name, .nameDesc: return .name
        case .random: return .random
        }
    }

    var isAscending: Bool {
        switch self {
        case .addedAsc, .ratingAsc, .yearAsc, .name: return true
        case .added, .rating, .year, .nameDesc, .random: return false
        }
    }

    var supportsDirection: Bool { field.supportsDirection }

    var label: String {
        switch self {
        case .added: return "最近入库"
        case .addedAsc: return "最早入库"
        case .rating: return "评分"
        case .ratingAsc: return "评分"
        case .year: return "上映日期"
        case .yearAsc: return "上映日期"
        case .name: return "片名"
        case .nameDesc: return "片名"
        case .random: return "随便看"
        }
    }

    func toggledDirection() -> CinemaSortOption {
        switch self {
        case .added: return .addedAsc
        case .addedAsc: return .added
        case .rating: return .ratingAsc
        case .ratingAsc: return .rating
        case .year: return .yearAsc
        case .yearAsc: return .year
        case .name: return .nameDesc
        case .nameDesc: return .name
        case .random: return .random
        }
    }

    static func forField(_ field: CinemaSortField, ascending: Bool? = nil) -> CinemaSortOption {
        let asc = ascending ?? field.defaultAscending
        switch field {
        case .added: return asc ? .addedAsc : .added
        case .rating: return asc ? .ratingAsc : .rating
        case .year: return asc ? .yearAsc : .year
        case .name: return asc ? .name : .nameDesc
        case .random: return .random
        }
    }
}

/// 片库首屏与流派轻量磁盘缓存（仅存已排序首屏，按服务器隔离，重启 App 切分类 0ms 秒开）。
enum CinemaLibraryDiskCache {
    struct PageSnapshot: Codable {
        let items: [CinemaCard]
        let total: Int
        let fetchedAt: Date
    }

    struct GenresSnapshot: Codable {
        let genres: [String]
        let fetchedAt: Date
    }

    private static let writer = DispatchQueue(label: "org.hakoniwa.cinema.library-disk-cache", qos: .utility)

    private static func dir(server: String) -> URL {
        let host = URL(string: server)?.host ?? "default"
        let safe = host.replacingOccurrences(of: "[^A-Za-z0-9._-]", with: "_", options: .regularExpression)
        return URL.cachesDirectory.appending(path: "HakoniwaCinema/Library/\(safe)")
    }

    private static func sanitize(_ raw: String) -> String {
        raw.replacingOccurrences(of: "[^A-Za-z0-9._-]", with: "_", options: .regularExpression)
    }

    static func loadPage(server: String, viewID: String, sort: CinemaSortOption, watched: CinemaWatchedFilter, genre: String) -> PageSnapshot? {
        guard sort != .random else { return nil }
        let name = "page-\(sanitize(viewID))-\(sort.rawValue)-\(watched.rawValue)-\(sanitize(genre)).json"
        let url = dir(server: server).appending(path: name)
        guard let bytes = try? Data(contentsOf: url),
              let snap = try? JSONDecoder().decode(PageSnapshot.self, from: bytes),
              (0...(7 * 86400)).contains(Date().timeIntervalSince(snap.fetchedAt)) else { return nil }
        return snap
    }

    static func savePage(_ snap: PageSnapshot, server: String, viewID: String, sort: CinemaSortOption, watched: CinemaWatchedFilter, genre: String) {
        guard sort != .random else { return }
        let name = "page-\(sanitize(viewID))-\(sort.rawValue)-\(watched.rawValue)-\(sanitize(genre)).json"
        let url = dir(server: server).appending(path: name)
        let prefix = Array(snap.items.prefix(60))
        let compact = PageSnapshot(items: prefix, total: snap.total, fetchedAt: snap.fetchedAt)
        writer.async {
            try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            if let data = try? JSONEncoder().encode(compact) {
                try? data.write(to: url, options: .atomic)
            }
        }
    }

    static func loadGenres(server: String, viewID: String) -> [String]? {
        let url = dir(server: server).appending(path: "genres-\(sanitize(viewID)).json")
        guard let bytes = try? Data(contentsOf: url),
              let snap = try? JSONDecoder().decode(GenresSnapshot.self, from: bytes),
              (0...(7 * 86400)).contains(Date().timeIntervalSince(snap.fetchedAt)) else { return nil }
        return snap.genres
    }

    static func saveGenres(_ genres: [String], server: String, viewID: String) {
        let url = dir(server: server).appending(path: "genres-\(sanitize(viewID)).json")
        let snap = GenresSnapshot(genres: genres, fetchedAt: Date())
        writer.async {
            try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            if let data = try? JSONEncoder().encode(snap) {
                try? data.write(to: url, options: .atomic)
            }
        }
    }

    static func clear(server: String) {
        let root = dir(server: server)
        writer.async {
            try? FileManager.default.removeItem(at: root)
        }
    }
}

enum CinemaWatchedFilter: String, CaseIterable, Identifiable {
    case all = ""
    case unplayed = "unplayed"
    case played = "played"

    var id: String { rawValue }
    var label: String {
        switch self {
        case .all: return "全部"
        case .unplayed: return "未看"
        case .played: return "已看"
        }
    }
}

@MainActor
@Observable
final class CinemaStore {
    static let defaultServer = "https://hakoniwa.example.com"
    private static let serverDefaultsKey = "cinema.mac.serverURL"

    // MARK: - 认证与连接
    var serverURL: String
    var client: CinemaClient?
    var me: CinemaMe?
    var isAuthenticating = false
    var authError: String?
    private(set) var authEpoch = 0
    @ObservationIgnored private var hasRestoredCachedMe = false
    @ObservationIgnored private var pendingDeepLink: URL?

    var isSignedIn: Bool { client != nil && me != nil }
    var isOwner: Bool { me?.isOwner == true }

    // MARK: - 主导航与片库状态
    var activeSection: CinemaSection = .continueWatching
    var lastLibrarySection: CinemaSection = .continueWatching
    var connected = true
    var disconnectDetail: String?
    var views: [CinemaLibraryView] = []
    var continueItems: [CinemaCard] = []
    var libraryItems: [CinemaCard] = []
    var libraryTotal = 0
    var libraryGenres: [String] = []
    var sortOption: CinemaSortOption = .added
    var watchedFilter: CinemaWatchedFilter = .all
    var selectedGenre: String = ""
    var isLoadingHome = false
    var isLoadingLibrary = false
    var isLoadingMore = false
    var isReshuffling = false
    var homeError: String?
    var loadMoreError: String?
    var isScrolledDeep = false

    struct LibraryCacheKey: Hashable {
        let viewID: String
        let sort: CinemaSortOption
        let watched: CinemaWatchedFilter
        let genre: String
    }

    struct LibraryCacheEntry {
        var items: [CinemaCard]
        var total: Int
        var fetchedAt: Date
    }

    struct LibraryFilterState: Equatable {
        var sort: CinemaSortOption
        var watched: CinemaWatchedFilter
        var genre: String
    }

    struct DetailCacheEntry {
        var detail: CinemaItemDetail
        var fetchedAt: Date
    }

    struct EpisodesCacheEntry {
        var episodes: [CinemaCard]
        var fetchedAt: Date
    }

    static let libraryCacheTTL: TimeInterval = 90
    static let detailCacheTTL: TimeInterval = 120
    private static let defaultSortKey = "cinema.mac.defaultSort"
    private static let posterScaleKey = "cinema.mac.posterScale"
    private static let recentSearchesKey = "cinema.mac.recentSearches"
    private static let hideSpoilersKey = "cinema.mac.hideUnwatchedSpoilers"
    static let maxRecentSearches = 8
    private static let logger = Logger(subsystem: "org.hakoniwa.cinema", category: "store")

    // MARK: - 桌面体验偏好（海报缩放密度 / 防剧透 / 最近搜索）
    var posterScale: Double = 1.0
    var hideUnwatchedSpoilers: Bool = false
    var recentSearches: [String] = []
    @ObservationIgnored private var recentSearchDwellTask: Task<Void, Never>?

    @ObservationIgnored private var genresCache: [String: [String]] = [:]
    @ObservationIgnored private(set) var libraryCache: [LibraryCacheKey: LibraryCacheEntry] = [:]
    @ObservationIgnored private(set) var detailCache: [String: DetailCacheEntry] = [:]
    @ObservationIgnored private(set) var episodesCache: [String: EpisodesCacheEntry] = [:]
    @ObservationIgnored private(set) var viewFilters: [String: LibraryFilterState] = [:]
    @ObservationIgnored private var homeLoadedAt: Date?
    @ObservationIgnored private var homeGeneration = 0
    @ObservationIgnored private var libraryGeneration = 0
    @ObservationIgnored private var genresGeneration = 0
    @ObservationIgnored private var libraryTask: Task<Void, Never>?
    @ObservationIgnored private var genresTask: Task<Void, Never>?
    @ObservationIgnored private var prefetchTask: Task<Void, Never>?

    var hasActiveLibraryFilters: Bool {
        watchedFilter != .all || !selectedGenre.isEmpty || sortOption != .added
    }

    // MARK: - 焦点大剧照（悬停 220ms 柔切背景）
    var heroCard: CinemaCard?
    @ObservationIgnored private var hoverTask: Task<Void, Never>?

    // MARK: - 搜索与直链入口
    var searchText = ""
    var searchResults: [CinemaCard] = []
    var isSearching = false
    var searchRelated = false
    var searchError: String?
    var searchFocusRequest = 0
    @ObservationIgnored private var searchGeneration = 0
    @ObservationIgnored private var searchTask: Task<Void, Never>?

    var isSearchDirectLink: Bool {
        Self.isDirectMediaLink(searchText)
    }

    // MARK: - 详情页导航栈
    var detailStack: [String] = []
    var currentDetail: CinemaItemDetail?
    var detailPreviewCard: CinemaCard?
    var detailPerson: (person: ExplorePerson, path: String)?
    var isLoadingDetail = false
    var detailError: String?
    var selectedSeasonID: String?
    var defaultSeasonID: String?
    var selectedVersionID: String?
    var isLoadingEpisodes = false
    @ObservationIgnored private var detailGeneration = 0
    @ObservationIgnored private var episodesGeneration = 0
    @ObservationIgnored private var detailTask: Task<Void, Never>?
    @ObservationIgnored private var episodesTask: Task<Void, Never>?

    // MARK: - 追番放送表
    var discovery = CinemaDiscovery()
    var schedule: CinemaScheduleResponse?
    var scheduleSearchQuery = ""
    var isLoadingSchedule = false
    var scheduleError: String?
    private(set) var scheduleLoadedAt: Date?
    @ObservationIgnored private var scheduleRetryAfter: Date?
    @ObservationIgnored var scheduleCache = CinemaScheduleCache()
    @ObservationIgnored private var scheduleTask: Task<Void, Never>?

    // MARK: - 找片与入库
    var ingestQuery = ""
    var mediaSources: CinemaMediaSourcesResponse?
    var mediaResolve: CinemaMediaResolveResponse?
    var mediaJobs: CinemaMediaJobsResponse?
    var isSearchingSources = false
    var isLoadingJobs = false
    var isRunningIngest = false
    var savingPick: Int?
    var ingestStatusBanner: String?
    var ingestBannerIsError = false
    var pendingRetryID: Int?
    var pendingRetryKind: String?
    @ObservationIgnored private var resolveGeneration = 0

    // MARK: - 问虹夏侧栏（挂在 Store 上避免关抽屉丢草稿和中断流式回复）
    var showNijikaDrawer = false
    var nijikaContext = CinemaNijikaContext(itemID: "", title: "影厅", subtitle: "", summary: "", prefill: "")
    var hasExplicitNijikaContext = false
    var nijikaChat = CinemaNijikaChat()

    // MARK: - 全局统一搜索面板（⌘K）、空格 QuickLook 与海报墙键盘焦点
    var showCommandPalette = false
    var quickLookCard: CinemaCard?
    var focusedWallCardID: String?
    var isPosterWallHeroVisible = true

    var activeIngestCount: Int {
        guard let jobs = mediaJobs?.jobs else { return 0 }
        return jobs.filter { ["queued", "running", "waiting", "downloading"].contains($0.status) }.count
    }

    /// 自动跟随当前浏览作品的虹夏上下文（点具体片子/台词时优先显示显式上下文，否则自动同步当前详情/探索/正在播放）。
    var effectiveNijikaContext: CinemaNijikaContext {
        if hasExplicitNijikaContext && !nijikaContext.title.isEmpty {
            return nijikaContext
        }
        if let d = currentDetail {
            let sub = [d.year.map(String.init), d.genres.prefix(2).joined(separator: "/")].compactMap { $0 }.joined(separator: " · ")
            return CinemaNijikaContext(itemID: d.id, title: d.name, subtitle: sub, summary: d.overview, prefill: "")
        }
        if let exp = discovery.details ?? discovery.selected {
            let sub = [exp.year, exp.platform ?? exp.kind.label].filter { !$0.isEmpty }.joined(separator: " · ")
            return CinemaNijikaContext(itemID: exp.embyId ?? "", title: exp.title, subtitle: sub, summary: exp.overview ?? "", prefill: "")
        }
        if let playing = nowPlayingTitle, !playing.isEmpty {
            return CinemaNijikaContext(itemID: "", title: playing, subtitle: "正在播放", summary: "", prefill: "")
        }
        if let hero = heroCard {
            return CinemaNijikaContext(itemID: hero.detailTargetID, title: hero.displayTitle, subtitle: hero.subtitleLine, summary: hero.overview, prefill: "")
        }
        return nijikaContext
    }

    var currentPosterWallCards: [CinemaCard] {
        if !searchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return searchResults
        }
        switch lastLibrarySection {
        case .continueWatching: return continueItems
        case .library: return libraryItems
        case .discover, .schedule, .ingest: return []
        }
    }

    // MARK: - 正在播放状态（主窗顶栏一键唤回播放窗）
    var nowPlayingTitle: String?
    var nowPlayingPaused = false
    @ObservationIgnored private var playGeneration = 0

    // MARK: - 全局带动作 Toast
    var toast: CinemaToast?
    @ObservationIgnored private var toastTask: Task<Void, Never>?

    // MARK: - 原生播放器控制器
    #if os(macOS)
    @ObservationIgnored lazy var playerController = CinemaPlayerWindowController(store: self)
    #elseif os(iOS)
    @ObservationIgnored lazy var playerController = CinemaIOSPlaybackCoordinator(store: self)
    #endif

    init(loadAccount: Bool = true) {
        let savedServer = UserDefaults.standard.string(forKey: Self.serverDefaultsKey)
            ?? (Bundle.main.object(forInfoDictionaryKey: "HAKONIWA_SERVER") as? String)
            ?? Self.defaultServer
        self.serverURL = savedServer.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? Self.defaultServer : savedServer

        let ud = UserDefaults.standard
        if ud.object(forKey: Self.posterScaleKey) != nil {
            self.posterScale = Self.clampPosterScale(ud.double(forKey: Self.posterScaleKey))
        }
        self.hideUnwatchedSpoilers = ud.bool(forKey: Self.hideSpoilersKey)
        self.recentSearches = ud.stringArray(forKey: Self.recentSearchesKey) ?? []

        if loadAccount {
            let savedKey = CinemaKeychain.load(account: "api_key") ?? ""
            let savedSession = CinemaKeychain.load(account: "hk_session")
            if !savedKey.isEmpty || (savedSession != nil && !(savedSession!.isEmpty)) {
                self.client = try? CinemaClient(server: self.serverURL, key: savedKey, sessionToken: savedSession)
                // 冷启动秒开本地快照与上次已核实身份（后台联网后静默对账，401/403 再回登录页）
                if let cachedMe = CinemaHomeSnapshotCache.loadMe(server: self.serverURL) {
                    self.me = cachedMe
                    self.hasRestoredCachedMe = true
                }
                if let snap = CinemaHomeSnapshotCache.load(server: self.serverURL) {
                    self.connected = snap.connected
                    self.views = snap.views
                    self.continueItems = snap.continueItems
                    self.heroCard = snap.continueItems.first
                }
            }
        }
    }

    // MARK: - 直链识别（对齐原版 cinema-search-input.js，含磁力/ed2k/115/影视站与裸 hash）

    static func isDirectMediaLink(_ raw: String) -> Bool {
        let s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !s.isEmpty else { return false }
        let lower = s.lowercased()
        if lower.hasPrefix("magnet:") || lower.hasPrefix("ed2k:")
            || lower.hasPrefix("http://") || lower.hasPrefix("https://")
            || lower.contains("115.com/s/") || lower.contains("115cdn.com/s/") || lower.contains("anxia.com/s/") {
            return true
        }
        // 40 位十六进制 InfoHash 或 32 位 Base32 InfoHash
        if s.count == 40, s.unicodeScalars.allSatisfy({
            ($0.value >= 48 && $0.value <= 57) || ($0.value >= 65 && $0.value <= 70) || ($0.value >= 97 && $0.value <= 102)
        }) {
            return true
        }
        if s.count == 32, s.unicodeScalars.allSatisfy({
            ($0.value >= 65 && $0.value <= 90) || ($0.value >= 97 && $0.value <= 122) || ($0.value >= 50 && $0.value <= 55)
        }) {
            return true
        }
        return false
    }

    // MARK: - Toast（支持撤销/重试按钮）

    func showToast(_ message: String, isError: Bool = false, actionLabel: String? = nil, duration: Double = 3.8, action: (@MainActor () -> Void)? = nil) {
        toast = CinemaToast(message: message, isError: isError, actionLabel: actionLabel, action: action)
        toastTask?.cancel()
        toastTask = Task {
            let secs = actionLabel != nil ? max(duration, 5.5) : duration
            try? await Task.sleep(for: .seconds(secs))
            if !Task.isCancelled { toast = nil }
        }
    }

    func dismissToast() {
        toastTask?.cancel()
        toast = nil
    }

    func requestSearchFocus() {
        searchFocusRequest += 1
    }

    // MARK: - 海报缩放密度 / 防剧透 / 最近搜索

    static func clampPosterScale(_ raw: Double) -> Double {
        max(0.75, min(1.35, (raw * 100).rounded() / 100))
    }

    func setPosterScale(_ value: Double) {
        let clamped = Self.clampPosterScale(value)
        guard abs(clamped - posterScale) > 0.005 else { return }
        posterScale = clamped
        UserDefaults.standard.set(clamped, forKey: Self.posterScaleKey)
    }

    func adjustPosterScale(delta: Double) {
        setPosterScale(posterScale + delta)
    }

    func resetPosterScale() {
        setPosterScale(1.0)
    }

    func toggleHideUnwatchedSpoilers() {
        hideUnwatchedSpoilers.toggle()
        UserDefaults.standard.set(hideUnwatchedSpoilers, forKey: Self.hideSpoilersKey)
    }

    func recordRecentSearch(_ raw: String) {
        let q = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard q.count >= 2, !Self.isDirectMediaLink(q) else { return }
        var next = recentSearches.filter { $0.caseInsensitiveCompare(q) != .orderedSame }
        next.insert(q, at: 0)
        if next.count > Self.maxRecentSearches {
            next = Array(next.prefix(Self.maxRecentSearches))
        }
        recentSearches = next
        UserDefaults.standard.set(next, forKey: Self.recentSearchesKey)
    }

    func removeRecentSearch(_ term: String) {
        recentSearches.removeAll { $0 == term }
        UserDefaults.standard.set(recentSearches, forKey: Self.recentSearchesKey)
    }

    func clearRecentSearches() {
        recentSearches = []
        UserDefaults.standard.removeObject(forKey: Self.recentSearchesKey)
    }

    // MARK: - 登录与会话恢复（带 authEpoch 世代隔离防旧 401 误杀）

    func restoreSessionIfPossible() async {
        // 新窗口也会运行 .task，仅在未登录或刚从冷启动本地缓存恢复时核验一次，避免切换 authEpoch 丢弃在途请求。
        guard let client, (!isSignedIn || hasRestoredCachedMe), !isAuthenticating else { return }
        let startEpoch = authEpoch
        let hadCachedMe = hasRestoredCachedMe && (me != nil)
        isAuthenticating = true
        authError = nil
        defer { isAuthenticating = false }
        do {
            let identity: CinemaMe
            if hadCachedMe {
                // 已有本地身份快照时，并发校验 /api/me 与刷新首页，省掉冷启动串行 RTT
                async let meTask = client.get("api/me", as: CinemaMe.self, owner: client.sessionToken != nil)
                async let homeTask: Void = loadHome(preserveLibrary: true)
                identity = try await meTask
                guard authEpoch == startEpoch else { return }
                let changed = (me != identity)
                me = identity
                hasRestoredCachedMe = false
                CinemaHomeSnapshotCache.saveMe(identity, server: serverURL)
                if changed {
                    authEpoch += 1
                    await loadHome(preserveLibrary: false)
                } else {
                    await homeTask
                }
                consumePendingDeepLinkIfNeeded()
            } else {
                identity = try await client.get("api/me", as: CinemaMe.self, owner: client.sessionToken != nil)
                guard authEpoch == startEpoch else { return }
                me = identity
                hasRestoredCachedMe = false
                CinemaHomeSnapshotCache.saveMe(identity, server: serverURL)
                authEpoch += 1
                await loadHome(preserveLibrary: false)
                consumePendingDeepLinkIfNeeded()
            }
        } catch {
            guard authEpoch == startEpoch else { return }
            if case let CinemaFailure.http(code, _) = error, [401, 403].contains(code) {
                // 会话确已失效：清空内存与本地快照并清除失效凭据，避免旧账号海报在登录前闪现
                me = nil
                hasRestoredCachedMe = false
                views = []
                continueItems = []
                libraryItems = []
                heroCard = nil
                CinemaHomeSnapshotCache.clear(server: serverURL)
                CinemaLibraryDiskCache.clear(server: serverURL)
                clearSchedule()
                CinemaClient.clearImageAuth()
                authError = "登录已过期，请重新验证。"
            } else if hadCachedMe {
                // 临时断网/超时：保留本地快照可供浏览，并给可点击重试的轻提示
                showToast("暂时连不上服务器，先展示本地缓存", isError: true, actionLabel: "重试") { [weak self] in
                    Task { await self?.restoreSessionIfPossible() }
                }
            } else {
                me = nil
                hasRestoredCachedMe = false
                authError = error.localizedDescription
            }
        }
    }

    func signInWithPasskey(server: String) async {
        let cleanServer = normalizeServer(server)
        isAuthenticating = true
        authError = nil
        defer { isAuthenticating = false }
        do {
            let tempClient = try CinemaClient(server: cleanServer, key: "", sessionToken: nil)
            let opt = try await tempClient.loginOptions()
            let credential = try await MacPasskeyLogin.assert(relyingParty: tempClient.relyingParty, challenge: opt.challenge)
            try await tempClient.login(challengeID: opt.id, credential: credential)
            guard let token = tempClient.sessionToken else { throw CinemaFailure.noSession }
            let identity = try await tempClient.get("api/me", as: CinemaMe.self, owner: true)

            try CinemaKeychain.save(token, account: "hk_session")
            serverURL = cleanServer
            UserDefaults.standard.set(cleanServer, forKey: Self.serverDefaultsKey)
            CinemaKeychain.clear(account: "api_key")
            client = tempClient
            me = identity
            hasRestoredCachedMe = false
            CinemaHomeSnapshotCache.saveMe(identity, server: cleanServer)
            authEpoch += 1
            await loadHome(preserveLibrary: false)
            consumePendingDeepLinkIfNeeded()
        } catch {
            let nsErr = error as NSError
            if nsErr.domain == "com.apple.AuthenticationServices.AuthorizationError", nsErr.code == 1001 {
                authError = "已取消通行密钥验证。"
            } else {
                authError = error.localizedDescription
            }
        }
    }

    func signInWithKey(server: String, apiKey: String) async {
        let cleanServer = normalizeServer(server)
        let cleanKey = apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanKey.isEmpty || cleanServer.contains("localhost") || cleanServer.contains("127.0.0.1") else {
            authError = "请输入箱庭 API Key。"
            return
        }
        isAuthenticating = true
        authError = nil
        defer { isAuthenticating = false }
        do {
            let tempClient = try CinemaClient(server: cleanServer, key: cleanKey, sessionToken: nil)
            let identity = try await tempClient.get("api/me", as: CinemaMe.self, owner: false)
            try CinemaKeychain.save(cleanKey, account: "api_key")
            serverURL = cleanServer
            UserDefaults.standard.set(cleanServer, forKey: Self.serverDefaultsKey)
            CinemaKeychain.clear(account: "hk_session")
            client = tempClient
            me = identity
            hasRestoredCachedMe = false
            CinemaHomeSnapshotCache.saveMe(identity, server: cleanServer)
            authEpoch += 1
            await loadHome(preserveLibrary: false)
            consumePendingDeepLinkIfNeeded()
        } catch {
            authError = error.localizedDescription
        }
    }

    func signOut() {
        playerController.closeIfOpen()
        CinemaWarmup.shared.cancel()
        playerController.cancelPendingProgressAndReset()
        dismissToast()
        libraryTask?.cancel()
        genresTask?.cancel()
        prefetchTask?.cancel()
        clearSchedule()
        searchTask?.cancel()
        detailTask?.cancel()
        episodesTask?.cancel()
        hoverTask?.cancel()

        CinemaKeychain.clear(account: "hk_session")
        CinemaKeychain.clear(account: "api_key")
        CinemaClient.clearImageAuth()
        CinemaHomeSnapshotCache.clear(server: serverURL)
        CinemaLibraryDiskCache.clear(server: serverURL)
        CinemaPendingProgressStore.shared.clear(server: serverURL)

        client = nil
        me = nil
        hasRestoredCachedMe = false
        authEpoch += 1
        playGeneration += 1
        activeSection = .continueWatching
        lastLibrarySection = .continueWatching
        views = []
        continueItems = []
        libraryItems = []
        libraryTotal = 0
        genresCache = [:]
        libraryCache = [:]
        detailCache = [:]
        episodesCache = [:]
        viewFilters = [:]
        homeLoadedAt = nil
        clearDetailState()
        heroCard = nil
        showNijikaDrawer = false
        nijikaChat = CinemaNijikaChat()
        nowPlayingTitle = nil
        nowPlayingPaused = false
    }

    func clearDetailState() {
        detailGeneration += 1
        episodesGeneration += 1
        detailTask?.cancel()
        episodesTask?.cancel()
        detailStack = []
        currentDetail = nil
        detailPreviewCard = nil
        detailPerson = nil
        detailError = nil
        isLoadingDetail = false
        isLoadingEpisodes = false
        selectedSeasonID = nil
        defaultSeasonID = nil
        selectedVersionID = nil
    }

    func openDetailPerson(_ person: ExplorePerson, path: String) {
        discovery.workFilter = "全部"
        discovery.workSort = "推荐"
        discovery.anchor = nil
        detailPerson = (person, path)
    }

    func visitWorkFromDetailPerson(_ work: ExploreTitle) {
        detailPerson = nil
        if let eid = work.embyId, !eid.isEmpty {
            openDetail(itemID: eid)
        } else {
            clearDetailState()
            discovery.open(work, client: client)
        }
    }

    /// 按当前选中的片库分类推导首页顶部焦点卡片（切到电影/番剧分类时优先跟随当前分类而非锁死继续观看第一部）。
    func preferredHeroCard() -> CinemaCard? {
        switch lastLibrarySection {
        case .continueWatching:
            return continueItems.first ?? libraryItems.first
        case .library:
            return libraryItems.first ?? heroCard ?? continueItems.first
        case .discover, .schedule, .ingest:
            return heroCard ?? continueItems.first ?? libraryItems.first
        }
    }

    func bringPlayerToFront() {
        playerController.bringToFront()
    }

    func quickSearchFromTag(_ keyword: String) {
        let q = keyword.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return }
        if nowPlayingTitle == nil { CinemaWarmup.shared.cancel() }
        clearDetailState()
        if activeSection == .schedule || activeSection == .ingest || activeSection == .discover {
            activeSection = lastLibrarySection
        }
        scheduleSearch(q)
        submitSearchImmediately()
    }

    private func normalizeServer(_ raw: String) -> String {
        var s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if !s.hasPrefix("http://") && !s.hasPrefix("https://") {
            s = "https://" + s
        }
        return s.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
    }

    // MARK: - 首页 & 片库加载（带世代号防竞态 + 保旧内容）

    func loadHome(preserveLibrary: Bool = true) async {
        guard let client else { return }
        if !preserveLibrary && client.server.scheme == "https" { ensureScheduleLoaded() }
        homeGeneration += 1
        let gen = homeGeneration
        let epoch = authEpoch
        if continueItems.isEmpty && views.isEmpty {
            isLoadingHome = true
        }
        homeError = nil
        defer {
            if homeGeneration == gen { isLoadingHome = false }
        }
        do {
            let resp = try await client.get(
                "api/cinema",
                as: CinemaHomeResponse.self,
                extraHeaders: ["x-cinema-layout": "wall"]
            )
            guard homeGeneration == gen, authEpoch == epoch else { return }
            connected = resp.connected
            disconnectDetail = resp.detail
            views = resp.views
            continueItems = resp.continueItems
            homeLoadedAt = Date()
            CinemaHomeSnapshotCache.save(resp, server: serverURL)

            if activeSection == .continueWatching && continueItems.isEmpty, let first = views.first {
                activeSection = .library(first)
                lastLibrarySection = .library(first)
                startLibraryLoad(view: first, reset: true, keepExisting: false)
            } else if case let .library(v) = activeSection {
                if !preserveLibrary || libraryItems.isEmpty {
                    startLibraryLoad(view: v, reset: true, keepExisting: !libraryItems.isEmpty)
                }
            } else if activeSection == .continueWatching {
                if heroCard == nil || !continueItems.contains(where: { $0.id == heroCard?.id }) {
                    heroCard = continueItems.first
                }
            }
            scheduleLibraryPrefetch()
            discovery.explore.warmCharts(client)
            flushPendingProgressIfNeeded(client: client, epoch: epoch)
            if isOwner && mediaJobs == nil {
                Task(priority: .utility) { [weak self] in
                    await self?.loadMediaJobs(refresh: false, silent: true)
                }
            }
        } catch {
            guard homeGeneration == gen, authEpoch == epoch else { return }
            if continueItems.isEmpty && libraryItems.isEmpty {
                homeError = error.localizedDescription
            } else {
                showToast("刷新片库失败：\(error.localizedDescription)", isError: true)
            }
        }
    }

    /// 播放结束/关窗时静默对账继续观看与当前详情，绝不重置已翻页的海报墙！
    func refreshAfterPlayback(itemID: String? = nil) async {
        invalidateLibraryCacheTimestamps()
        await loadHome(preserveLibrary: true)
        if let cur = currentDetail?.id {
            await loadDetail(itemID: cur, keepSeason: true)
        }
    }

    /// ⌘R / 菜单手动刷新当前停留的页面（详情 / 追番 / 找片 / 当前片库分类 / 继续观看）
    func refreshCurrentView() async {
        guard isSignedIn else { return }
        if let cur = currentDetail?.id {
            await loadDetail(itemID: cur, keepSeason: true)
            return
        }
        if let item = discovery.selected {
            discovery.open(item, client: client, fresh: true)
            return
        }
        switch activeSection {
        case .discover:
            await discovery.explore.start(client, fresh: true)
        case .continueWatching:
            invalidateLibraryCacheTimestamps()
            await loadHome(preserveLibrary: true)
        case let .library(view):
            invalidateLibraryCacheTimestamps()
            startLibraryLoad(view: view, reset: true, keepExisting: true)
            await loadHome(preserveLibrary: true)
        case .schedule:
            if discovery.archiveOpen {
                await discovery.archive.start(client, fresh: true)
                return
            }
            await ensureScheduleLoaded(forceRefresh: true)?.value
        case .ingest:
            await loadMediaJobs(refresh: true)
        }
    }

    /// 乐观应用本地最新播放进度（防关闭瞬间接口旧快照回弹）
    func applyLocalProgress(itemID: String, seconds: Double, duration: Double, finished: Bool) {
        let pos = finished ? 0 : seconds
        let pct = (duration > 0 && !finished) ? min(100, max(0, seconds / duration * 100)) : (finished ? 100 : 0)
        let updated = CinemaProgress(position: pos, duration: duration > 0 ? duration : nil, percent: pct, played: finished)
        if let idx = continueItems.firstIndex(where: { $0.id == itemID }) {
            continueItems[idx].progress = updated
        }
        if let idx = libraryItems.firstIndex(where: { $0.id == itemID }) {
            libraryItems[idx].progress = updated
        }
        // 同步更新内存缓存中对应片子的进度，切回该分类时不会回弹旧进度
        for key in libraryCache.keys {
            if let idx = libraryCache[key]?.items.firstIndex(where: { $0.id == itemID }) {
                libraryCache[key]?.items[idx].progress = updated
            }
        }
        if currentDetail?.id == itemID {
            currentDetail?.progress = updated
        }
        if let idx = currentDetail?.episodes.firstIndex(where: { $0.id == itemID }) {
            currentDetail?.episodes[idx].progress = updated
        }
    }

    func selectSection(_ section: CinemaSection) {
        let sameSection = (activeSection == section && detailStack.isEmpty && searchText.isEmpty)
        let returningToSameLibrary: Bool = {
            switch section {
            case .continueWatching, .library:
                return section == lastLibrarySection && searchText.isEmpty
            case .discover, .schedule, .ingest:
                return false
            }
        }()
        discovery.close()
        activeSection = section
        switch section {
        case .continueWatching, .library:
            lastLibrarySection = section
        case .discover, .schedule, .ingest:
            break
        }
        if nowPlayingTitle == nil { CinemaWarmup.shared.cancel() }
        clearDetailState()
        searchTask?.cancel()
        searchText = ""
        searchResults = []
        searchError = nil
        searchRelated = false

        switch section {
        case .continueWatching:
            if !returningToSameLibrary || heroCard == nil {
                heroCard = continueItems.first
            }
            let homeStale = homeLoadedAt.map { Date().timeIntervalSince($0) > 30 } ?? true
            if continueItems.isEmpty || homeStale {
                Task { await loadHome(preserveLibrary: true) }
            }
        case let .library(view):
            if !sameSection && !returningToSameLibrary {
                // 对照 tsukimi：按片库记住上次筛选与排序状态，切去继续观看/追番再切回不丢现场
                if let saved = viewFilters[view.id] {
                    selectedGenre = saved.genre
                    watchedFilter = saved.watched
                    sortOption = saved.sort
                } else {
                    selectedGenre = ""
                    watchedFilter = .all
                    sortOption = UserDefaults.standard.string(forKey: Self.defaultSortKey)
                        .flatMap(CinemaSortOption.init(rawValue:)) ?? .added
                }
                loadMoreError = nil
            } else if sortOption == .random {
                // 原版行为：在「随便看」模式下再次点当前页签直接换一批
                reshuffleRandom()
                return
            }
            startGenresLoad(viewID: view.id)
            openLibraryWithCache(view: view)
        case .discover:
            break
        case .schedule:
            if !discovery.archiveOpen { ensureScheduleLoaded() }
        case .ingest:
            Task { await loadMediaJobs(refresh: true) }
        }
    }

    func resetLibraryFilters() {
        guard case let .library(view) = activeSection else { return }
        selectedGenre = ""
        watchedFilter = .all
        sortOption = .added
        viewFilters[view.id] = LibraryFilterState(sort: .added, watched: .all, genre: "")
        UserDefaults.standard.set(CinemaSortOption.added.rawValue, forKey: Self.defaultSortKey)
        openLibraryWithCache(view: view, keepExistingOnMiss: true)
    }

    func updateLibraryFilter(genre: String? = nil, watched: CinemaWatchedFilter? = nil, sort: CinemaSortOption? = nil) {
        guard case let .library(view) = activeSection else { return }
        if let genre { selectedGenre = genre }
        if let watched { watchedFilter = watched }
        if let sort {
            sortOption = sort
            if sort != .random {
                UserDefaults.standard.set(sort.rawValue, forKey: Self.defaultSortKey)
            }
        }
        viewFilters[view.id] = LibraryFilterState(sort: sortOption, watched: watchedFilter, genre: selectedGenre)
        openLibraryWithCache(view: view, keepExistingOnMiss: true)
    }

    /// 分类切换优先命中内存 SWR 缓存（0ms 瞬切）；缓存过旧才静默后台刷新，不闪骨架屏。
    private func openLibraryWithCache(view: CinemaLibraryView, keepExistingOnMiss: Bool = false) {
        let key = LibraryCacheKey(viewID: view.id, sort: sortOption, watched: watchedFilter, genre: selectedGenre)
        if sortOption != .random, libraryCache[key] == nil,
           let disk = CinemaLibraryDiskCache.loadPage(server: serverURL, viewID: view.id, sort: sortOption, watched: watchedFilter, genre: selectedGenre) {
            libraryCache[key] = LibraryCacheEntry(items: disk.items, total: disk.total, fetchedAt: disk.fetchedAt)
        }
        if sortOption != .random, let cached = libraryCache[key] {
            libraryTask?.cancel()
            libraryGeneration += 1
            isLoadingLibrary = false
            isLoadingMore = false
            isReshuffling = false
            homeError = nil
            loadMoreError = nil
            libraryItems = cached.items
            libraryTotal = cached.total
            if let first = cached.items.first {
                heroCard = first
            }
            if Date().timeIntervalSince(cached.fetchedAt) > Self.libraryCacheTTL {
                startLibraryLoad(view: view, reset: true, keepExisting: true, silentRefresh: true)
            }
            return
        }
        startLibraryLoad(view: view, reset: true, keepExisting: keepExistingOnMiss)
    }

    /// 供单测与刷新流程注入/标记缓存失效。
    func seedLibraryCache(viewID: String, sort: CinemaSortOption = .added, watched: CinemaWatchedFilter = .all, genre: String = "", items: [CinemaCard], total: Int, fetchedAt: Date = Date()) {
        let key = LibraryCacheKey(viewID: viewID, sort: sort, watched: watched, genre: genre)
        libraryCache[key] = LibraryCacheEntry(items: items, total: total, fetchedAt: fetchedAt)
    }

    private func invalidateLibraryCacheTimestamps() {
        let past = Date.distantPast
        for key in libraryCache.keys {
            libraryCache[key]?.fetchedAt = past
        }
        for key in detailCache.keys {
            detailCache[key]?.fetchedAt = past
        }
        for key in episodesCache.keys {
            episodesCache[key]?.fetchedAt = past
        }
    }

    /// 首页就绪后后台并发静默预取前 4 个常用片库首屏与流派，并写入磁盘快照。
    private func scheduleLibraryPrefetch() {
        prefetchTask?.cancel()
        guard let client, !views.isEmpty else { return }
        let targets = Array(views.prefix(4))
        let epoch = authEpoch
        let server = serverURL
        prefetchTask = Task(priority: .utility) { [weak self] in
            // 轻错峰 120ms，随后并行预热常用片库首屏与流派
            try? await Task.sleep(for: .milliseconds(120))
            guard let self, !Task.isCancelled, self.authEpoch == epoch else { return }
            await withTaskGroup(of: Void.self) { group in
                for view in targets {
                    let viewID = view.id
                    let escaped = self.urlEsc(viewID)
                    let key = LibraryCacheKey(viewID: viewID, sort: .added, watched: .all, genre: "")
                    let needPage = self.libraryCache[key] == nil
                    let needGenres = self.genresCache[viewID] == nil
                    if needPage {
                        group.addTask {
                            let query = "?sort=added&offset=0&size=60"
                            guard let page = try? await client.get("api/cinema/library/\(escaped)\(query)", as: CinemaLibraryPage.self) else { return }
                            let now = Date()
                            CinemaLibraryDiskCache.savePage(.init(items: page.items, total: page.total, fetchedAt: now),
                                                            server: server, viewID: viewID, sort: .added, watched: .all, genre: "")
                            await MainActor.run {
                                guard !Task.isCancelled, self.authEpoch == epoch else { return }
                                if self.libraryCache[key] == nil {
                                    self.libraryCache[key] = LibraryCacheEntry(items: page.items, total: page.total, fetchedAt: now)
                                }
                            }
                        }
                    }
                    if needGenres {
                        group.addTask {
                            guard let resp = try? await client.get("api/cinema/library/\(escaped)/genres", as: CinemaGenresResponse.self) else { return }
                            CinemaLibraryDiskCache.saveGenres(resp.genres, server: server, viewID: viewID)
                            await MainActor.run {
                                guard !Task.isCancelled, self.authEpoch == epoch else { return }
                                self.genresCache[viewID] = resp.genres
                            }
                        }
                    }
                }
            }
        }
    }

    /// 随便看模式下「换一批影片」：保留当前墙直至新批次到达，失败保旧并提示
    func reshuffleRandom() {
        guard case let .library(view) = activeSection else { return }
        if sortOption != .random { sortOption = .random }
        guard !isReshuffling else { return }
        isReshuffling = true
        startLibraryLoad(view: view, reset: true, keepExisting: true, isReshuffle: true)
    }

    func previewHero(_ card: CinemaCard) {
        hoverTask?.cancel()
        hoverTask = Task {
            try? await Task.sleep(for: .milliseconds(220))
            guard !Task.isCancelled else { return }
            if heroCard?.id != card.id {
                heroCard = card
            }
        }
    }

    func cancelHeroPreview() {
        hoverTask?.cancel()
        hoverTask = nil
    }

    private func startGenresLoad(viewID: String) {
        if let cached = genresCache[viewID] {
            libraryGenres = cached
            return
        }
        if let disk = CinemaLibraryDiskCache.loadGenres(server: serverURL, viewID: viewID) {
            genresCache[viewID] = disk
            libraryGenres = disk
            return
        }
        genresTask?.cancel()
        genresGeneration += 1
        let gen = genresGeneration
        let server = serverURL
        genresTask = Task {
            guard let client else { return }
            if let resp = try? await client.get("api/cinema/library/\(urlEsc(viewID))/genres", as: CinemaGenresResponse.self),
               !Task.isCancelled, genresGeneration == gen {
                genresCache[viewID] = resp.genres
                libraryGenres = resp.genres
                CinemaLibraryDiskCache.saveGenres(resp.genres, server: server, viewID: viewID)
            } else if genresGeneration == gen {
                libraryGenres = []
            }
        }
    }

    func startLibraryLoad(view: CinemaLibraryView, reset: Bool, keepExisting: Bool = false, isReshuffle: Bool = false, silentRefresh: Bool = false) {
        if reset {
            libraryTask?.cancel()
            libraryGeneration += 1
            if !keepExisting {
                isLoadingLibrary = true
                libraryItems = []
                libraryTotal = 0
            } else if !isReshuffle && !silentRefresh {
                isLoadingLibrary = true
            }
            isLoadingMore = false
            homeError = nil
            loadMoreError = nil
        } else {
            // 同步上锁：在创建 Task 之前立即置 isLoadingMore = true，彻底根除同帧多张卡片触发 4~7 倍重复翻页请求！
            guard !isLoadingMore, !isLoadingLibrary, libraryItems.count < libraryTotal else { return }
            isLoadingMore = true
            loadMoreError = nil
        }
        let gen = libraryGeneration
        let epoch = authEpoch
        let currentSort = sortOption
        let currentWatched = watchedFilter
        let currentGenre = selectedGenre

        libraryTask = Task {
            await performLibraryLoad(
                view: view,
                reset: reset,
                keepExisting: keepExisting,
                isReshuffle: isReshuffle,
                generation: gen,
                epoch: epoch,
                sort: currentSort,
                watched: currentWatched,
                genre: currentGenre
            )
        }
    }

    private func performLibraryLoad(
        view: CinemaLibraryView,
        reset: Bool,
        keepExisting: Bool,
        isReshuffle: Bool,
        generation: Int,
        epoch: Int,
        sort: CinemaSortOption,
        watched: CinemaWatchedFilter,
        genre: String
    ) async {
        defer {
            if libraryGeneration == generation {
                isLoadingLibrary = false
                isLoadingMore = false
                isReshuffling = false
            }
        }
        guard let client else { return }

        let offset = reset ? 0 : libraryItems.count
        var comps = URLComponents()
        var qItems = [
            URLQueryItem(name: "sort", value: sort.rawValue),
            URLQueryItem(name: "offset", value: String(offset)),
            URLQueryItem(name: "size", value: "60"),
        ]
        if !watched.rawValue.isEmpty {
            qItems.append(URLQueryItem(name: "watched", value: watched.rawValue))
        }
        if !genre.isEmpty {
            qItems.append(URLQueryItem(name: "genre", value: genre))
        }
        comps.queryItems = qItems
        let query = comps.percentEncodedQuery.map { "?\($0)" } ?? ""

        do {
            let page = try await client.get("api/cinema/library/\(urlEsc(view.id))\(query)", as: CinemaLibraryPage.self)
            guard !Task.isCancelled, libraryGeneration == generation, authEpoch == epoch else { return }
            if reset {
                libraryItems = page.items
                if let first = page.items.first {
                    heroCard = first
                }
            } else {
                let existing = Set(libraryItems.map(\.id))
                libraryItems.append(contentsOf: page.items.filter { !existing.contains($0.id) })
            }
            libraryTotal = page.total
            if schedule != nil {
                var counts: [String: Int] = [:]
                for card in page.items where card.type == "Series" {
                    counts[card.id] = card.unplayed
                }
                updateScheduleCounts(counts)
            }
            if sort != .random {
                let cacheKey = LibraryCacheKey(viewID: view.id, sort: sort, watched: watched, genre: genre)
                let now = Date()
                libraryCache[cacheKey] = LibraryCacheEntry(items: libraryItems, total: libraryTotal, fetchedAt: now)
                if reset {
                    CinemaLibraryDiskCache.savePage(.init(items: page.items, total: page.total, fetchedAt: now),
                                                    server: serverURL, viewID: view.id, sort: sort, watched: watched, genre: genre)
                }
            }
            let missingDoubanIDs = page.items.compactMap { card -> String? in
                guard card.douban == nil, let id = card.imdbId, id.hasPrefix("tt") else { return nil }
                return id
            }
            if !missingDoubanIDs.isEmpty {
                let batchGen = generation
                let batchEpoch = epoch
                let batchClient = client
                Task { [weak self] in
                    guard let self else { return }
                    let fetched = await self.discovery.loadDoubanBatch(missingDoubanIDs, client: batchClient)
                    guard !fetched.isEmpty, self.libraryGeneration == batchGen, self.authEpoch == batchEpoch else { return }
                    var changed = false
                    for idx in self.libraryItems.indices {
                        if self.libraryItems[idx].douban == nil,
                           let imdb = self.libraryItems[idx].imdbId,
                           let db = fetched[imdb] {
                            self.libraryItems[idx].douban = db
                            changed = true
                        }
                    }
                    if changed, let hero = self.heroCard, hero.douban == nil,
                       let imdb = hero.imdbId, let db = fetched[imdb] {
                        self.heroCard?.douban = db
                    }
                }
            }
        } catch {
            guard !Task.isCancelled, libraryGeneration == generation, authEpoch == epoch else { return }
            if reset && libraryItems.isEmpty {
                homeError = error.localizedDescription
            } else if !reset {
                loadMoreError = "下一页读不到，已保留之前的影片"
            } else {
                showToast(isReshuffle ? "换一批失败，已保留当前影片" : "读取片库失败：\(error.localizedDescription)", isError: true)
            }
        }
    }

    // MARK: - 搜索（带防抖、世代号防竞态、直链分流与重试）

    func scheduleSearch(_ text: String) {
        searchText = text
        searchTask?.cancel()
        recentSearchDwellTask?.cancel()
        searchGeneration += 1
        searchError = nil

        let q = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else {
            searchResults = []
            searchRelated = false
            isSearching = false
            if activeSection == .continueWatching {
                heroCard = continueItems.first
            } else {
                heroCard = libraryItems.first ?? continueItems.first
            }
            return
        }

        // 粘贴直链时不拿去搜 Emby，提示用户按回车直达找片入库
        if Self.isDirectMediaLink(q) {
            isSearching = false
            return
        }

        let gen = searchGeneration
        searchTask = Task {
            try? await Task.sleep(for: .milliseconds(320))
            guard !Task.isCancelled, searchGeneration == gen else { return }
            await performSearch(q, generation: gen)
        }
    }

    func submitSearchImmediately() {
        let q = searchText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return }
        searchTask?.cancel()
        recentSearchDwellTask?.cancel()
        if Self.isDirectMediaLink(q) {
            selectSection(.ingest)
            Task { await searchOrResolveMedia(q) }
            return
        }
        recordRecentSearch(q)
        searchGeneration += 1
        let gen = searchGeneration
        searchTask = Task {
            await performSearch(q, generation: gen)
        }
    }

    func retrySearch() {
        submitSearchImmediately()
    }

    private func performSearch(_ q: String, generation: Int) async {
        guard let client else { return }
        let epoch = authEpoch
        isSearching = true
        searchError = nil
        defer {
            if searchGeneration == generation { isSearching = false }
        }
        var comps = URLComponents()
        comps.queryItems = [URLQueryItem(name: "q", value: q)]
        let qs = comps.percentEncodedQuery.map { "?\($0)" } ?? ""
        do {
            let resp = try await client.get("api/cinema/search\(qs)", as: CinemaSearchResponse.self)
            guard !Task.isCancelled, searchGeneration == generation, authEpoch == epoch else { return }
            searchResults = resp.items
            searchRelated = resp.related == true
            if let first = resp.items.first { heroCard = first }
            // 防前缀污染（对照 sashimi-apple）：防抖搜出非空结果并停顿 1.5s 未再改字才记入最近搜索
            if !resp.items.isEmpty {
                recentSearchDwellTask?.cancel()
                recentSearchDwellTask = Task { [weak self] in
                    try? await Task.sleep(for: .milliseconds(1500))
                    guard let self, !Task.isCancelled, self.searchGeneration == generation else { return }
                    self.recordRecentSearch(q)
                }
            }
        } catch {
            guard !Task.isCancelled, searchGeneration == generation, authEpoch == epoch else { return }
            searchError = error.localizedDescription
        }
    }

    // MARK: - 详情页 & 选集（SWR 缓存 0ms 瞬开 + 源卡片预铺底 + 等价去重 + 世代号防竞态）

    private func lookupCard(itemID: String) -> CinemaCard? {
        if let c = libraryItems.first(where: { $0.id == itemID || $0.detailTargetID == itemID }) { return c }
        if let c = continueItems.first(where: { $0.id == itemID || $0.detailTargetID == itemID }) { return c }
        if let c = searchResults.first(where: { $0.id == itemID || $0.detailTargetID == itemID }) { return c }
        if heroCard?.id == itemID || heroCard?.detailTargetID == itemID { return heroCard }
        return nil
    }

    func seedDetailCache(_ detail: CinemaItemDetail, fetchedAt: Date = Date()) {
        detailCache[detail.id] = DetailCacheEntry(detail: detail, fetchedAt: fetchedAt)
        if let sid = detail.seasonId, !detail.episodes.isEmpty {
            episodesCache["\(detail.id)|\(sid)"] = EpisodesCacheEntry(episodes: detail.episodes, fetchedAt: fetchedAt)
        }
        // 控制内存上限（保留最近 30 部详情 / 40 季分集）
        if detailCache.count > 30,
           let oldest = detailCache.min(by: { $0.value.fetchedAt < $1.value.fetchedAt })?.key {
            detailCache.removeValue(forKey: oldest)
        }
        if episodesCache.count > 40,
           let oldest = episodesCache.min(by: { $0.value.fetchedAt < $1.value.fetchedAt })?.key {
            episodesCache.removeValue(forKey: oldest)
        }
    }

    func openDetail(itemID: String) {
        if nowPlayingTitle == nil { CinemaWarmup.shared.cancelUnlessMatching(itemID) }
        guard !itemID.isEmpty else { return }
        hasExplicitNijikaContext = false
        quickLookCard = nil
        detailPerson = nil
        if detailStack.last != itemID {
            detailStack.append(itemID)
        }
        episodesTask?.cancel()
        isLoadingEpisodes = false
        selectedVersionID = nil
        detailPreviewCard = lookupCard(itemID: itemID)
        if currentDetail?.id != itemID {
            currentDetail = detailCache[itemID]?.detail
            isLoadingDetail = currentDetail == nil
            detailError = nil
        }
        detailTask?.cancel()
        detailTask = Task { await loadDetail(itemID: itemID, keepSeason: false) }
    }

    func popDetail() {
        hasExplicitNijikaContext = false
        if detailPerson != nil {
            detailPerson = nil
            return
        }
        if detailStack.isEmpty { discovery.back(client: client); return }
        if nowPlayingTitle == nil { CinemaWarmup.shared.cancel() }
        detailTask?.cancel()
        episodesTask?.cancel()
        isLoadingEpisodes = false
        if !detailStack.isEmpty { detailStack.removeLast() }
        if let prev = detailStack.last {
            selectedVersionID = nil
            detailPreviewCard = lookupCard(itemID: prev)
            currentDetail = detailCache[prev]?.detail
            isLoadingDetail = currentDetail == nil
            detailTask = Task { await loadDetail(itemID: prev, keepSeason: false) }
        } else {
            clearDetailState()
        }
    }

    func retryDetail() {
        guard let id = detailStack.last else { return }
        detailTask?.cancel()
        detailTask = Task { await loadDetail(itemID: id, keepSeason: false, forceRefresh: true) }
    }

    private func warmDetail(_ detail: CinemaItemDetail) {
        guard nowPlayingTitle == nil, detailStack.last == detail.id, let client else { return }
        let id = detail.type == "Series" ? detail.next?.id ?? detail.episodes.first?.id : detail.id
        if let id { CinemaWarmup.shared.prepare(id, client: client) }
    }

    func loadDetail(itemID: String, keepSeason: Bool = false, forceRefresh: Bool = false) async {
        detailGeneration += 1
        let gen = detailGeneration
        let epoch = authEpoch
        let prevSeason = keepSeason ? selectedSeasonID : nil
        var initialCachedSeason: String?
        detailError = nil

        // 对照 tsukimi SWR：缓存命中 0ms 瞬开；未过期且非强刷则直接返回，过期后静默后台刷新且等价去重
        if !forceRefresh, let cached = detailCache[itemID] {
            let defSeason = cached.detail.seasonId ?? cached.detail.seasons.first?.id
            defaultSeasonID = defSeason
            if currentDetail != cached.detail {
                currentDetail = cached.detail
            }
            warmDetail(cached.detail)
            if prevSeason == nil {
                let s = cached.detail.seasonId ?? defSeason
                selectedSeasonID = s
                initialCachedSeason = s
            }
            isLoadingDetail = false
            if Date().timeIntervalSince(cached.fetchedAt) <= Self.detailCacheTTL && !keepSeason {
                return
            }
        } else if currentDetail?.id != itemID {
            currentDetail = nil
            isLoadingDetail = true
        }

        guard let client else {
            if detailGeneration == gen { isLoadingDetail = false }
            return
        }
        defer {
            if detailGeneration == gen { isLoadingDetail = false }
        }
        do {
            var detail = try await client.get("api/cinema/item/\(urlEsc(itemID))", as: CinemaItemDetail.self)
            guard !Task.isCancelled, detailGeneration == gen, authEpoch == epoch else { return }

            let defSeason = detail.seasonId ?? detail.seasons.first?.id
            defaultSeasonID = defSeason

            // 若需保留用户所选季（或 SWR 期间用户已主动切季），与原版 cinema-detail-read.js 一致先原子拉齐再发布
            let userSwitchedSeason = (initialCachedSeason != nil && selectedSeasonID != nil && selectedSeasonID != initialCachedSeason) ? selectedSeasonID : nil
            let desiredSeason = prevSeason ?? userSwitchedSeason
            if let kept = desiredSeason, kept != detail.seasonId, detail.seasons.contains(where: { $0.id == kept }) {
                if let epResp = try? await client.get(
                    "api/cinema/episodes/\(urlEsc(detail.id))/\(urlEsc(kept))",
                    as: CinemaEpisodesResponse.self
                ) {
                    guard !Task.isCancelled, detailGeneration == gen, authEpoch == epoch else { return }
                    detail.episodes = epResp.episodes
                    detail.seasonId = kept
                }
            }
            seedDetailCache(detail)
            if detail.type == "Series", let count = detail.unplayed {
                updateScheduleCounts([detail.id: count])
            }
            if currentDetail != detail {
                currentDetail = detail
            }
            warmDetail(detail)
            selectedSeasonID = detail.seasonId ?? defSeason
            if let sel = selectedVersionID, !detail.versions.contains(where: { $0.id == sel }) {
                selectedVersionID = nil
            }
        } catch {
            guard !Task.isCancelled, detailGeneration == gen, authEpoch == epoch else { return }
            if currentDetail == nil {
                detailError = error.localizedDescription
            } else {
                showToast("刷新详情失败：\(error.localizedDescription)", isError: true)
            }
        }
    }

    func selectSeason(seriesID: String, seasonID: String) {
        episodesTask?.cancel()
        episodesGeneration += 1
        let gen = episodesGeneration
        let epoch = authEpoch
        let previousSeasonID = currentDetail?.seasonId ?? selectedSeasonID
        selectedSeasonID = seasonID

        let cacheKey = "\(seriesID)|\(seasonID)"
        if let cached = episodesCache[cacheKey] {
            currentDetail?.episodes = cached.episodes
            currentDetail?.seasonId = seasonID
            isLoadingEpisodes = false
            if Date().timeIntervalSince(cached.fetchedAt) <= Self.detailCacheTTL {
                return
            }
        } else {
            isLoadingEpisodes = true
        }

        episodesTask = Task {
            defer {
                if episodesGeneration == gen { isLoadingEpisodes = false }
            }
            guard let client else { return }
            do {
                let resp = try await client.get(
                    "api/cinema/episodes/\(urlEsc(seriesID))/\(urlEsc(seasonID))",
                    as: CinemaEpisodesResponse.self
                )
                guard !Task.isCancelled, episodesGeneration == gen, authEpoch == epoch, currentDetail?.id == seriesID else { return }
                episodesCache[cacheKey] = EpisodesCacheEntry(episodes: resp.episodes, fetchedAt: Date())
                if currentDetail?.episodes != resp.episodes || currentDetail?.seasonId != seasonID {
                    currentDetail?.episodes = resp.episodes
                    currentDetail?.seasonId = seasonID
                }
            } catch {
                guard !Task.isCancelled, episodesGeneration == gen, authEpoch == epoch else { return }
                if episodesCache[cacheKey] == nil {
                    selectedSeasonID = previousSeasonID
                    showToast("读取分集失败：\(error.localizedDescription)", isError: true)
                }
            }
        }
    }

    /// 详情页「匹配有误」一键草拟给虹夏的纠错提示（与原版 cinema-detail-read.js 保持一致）
    func draftMatchCorrection(for detail: CinemaItemDetail) {
        let ver = detail.versions.first(where: { $0.id == selectedVersionID })
            ?? detail.versions.first(where: \.selected)
            ?? detail.versions.first
        let parts: [String] = [
            detail.name,
            detail.year.map(String.init),
            detail.kindLabel,
        ].compactMap { $0 }
        let identity = parts.joined(separator: " · ")
        let scope = detail.type == "Series" ? "当前剧集" : (ver?.id.isEmpty == false ? "当前片源" : "当前条目")
        let verPart = (ver?.id.isEmpty == false) ? "，版本 \(ver!.id)" : ""
        let prompt = "请核对影厅的\(scope)「\(identity)」（Emby \(detail.id)\(verPart)）是否匹配有误。请先给出候选、依据和受影响条目，等我确认再纠正，保留原片和进度。"
        openAskNijika(
            itemID: detail.id,
            title: detail.name,
            subtitle: identity,
            summary: detail.overview,
            prefill: prompt
        )
    }

    // MARK: - 标为已看 / 移出继续观看（带可点击「撤销」Toast）

    func setPlayed(itemID: String, played: Bool, showUndo: Bool = true) async {
        guard let client else { return }
        let epoch = authEpoch
        do {
            try await client.postVoid("api/cinema/played", json: ["id": itemID, "played": played])
            guard authEpoch == epoch else { return }
            if showUndo {
                showToast(played ? "已标为看过" : "已标为未看", actionLabel: "撤销") { [weak self] in
                    guard let self, self.authEpoch == epoch else { return }
                    Task { await self.setPlayed(itemID: itemID, played: !played, showUndo: false) }
                }
            } else {
                showToast("已撤销")
            }
            if let cur = currentDetail?.id {
                await loadDetail(itemID: cur, keepSeason: true)
            }
            invalidateLibraryCacheTimestamps()
            await loadHome(preserveLibrary: true)
        } catch {
            guard authEpoch == epoch else { return }
            showToast("操作失败：\(error.localizedDescription)", isError: true)
        }
    }

    func hideFromContinue(itemID: String, hide: Bool = true, showUndo: Bool = true) async {
        guard let client else { return }
        let epoch = authEpoch
        do {
            try await client.postVoid("api/cinema/continue/hide", json: ["id": itemID, "hide": hide])
            guard authEpoch == epoch else { return }
            if hide {
                continueItems.removeAll { $0.id == itemID }
                if heroCard?.id == itemID { heroCard = continueItems.first }
                if showUndo {
                    showToast("已从继续观看移出", actionLabel: "撤销") { [weak self] in
                        guard let self, self.authEpoch == epoch else { return }
                        Task { await self.hideFromContinue(itemID: itemID, hide: false, showUndo: false) }
                    }
                }
            } else {
                showToast("已恢复到继续观看")
                await loadHome(preserveLibrary: true)
            }
        } catch {
            guard authEpoch == epoch else { return }
            showToast("操作失败：\(error.localizedDescription)", isError: true)
        }
    }

    // MARK: - 播放调度

    func playItem(
        id: String,
        sourceID: String = "",
        preferredVersionLabel: String? = nil,
        fromStart: Bool = false,
        startOverride: Double? = nil,
        fromPlayerSwitch: Bool = false,
        expectedGeneration: Int? = nil
    ) async {
        guard let client else { return }
        let gen: Int
        if let expectedGeneration {
            gen = expectedGeneration
        } else {
            playGeneration += 1
            gen = playGeneration
        }
        let epoch = authEpoch
        var path = "api/cinema/play/\(urlEsc(id))"
        if !sourceID.isEmpty {
            var comps = URLComponents()
            comps.queryItems = [URLQueryItem(name: "source", value: sourceID)]
            if let q = comps.percentEncodedQuery {
                path += "?\(q)"
            }
        }
        do {
            var info = try await client.get(path, as: CinemaPlayInfo.self)
            guard playGeneration == gen, authEpoch == epoch else { return }
            // 跨集版本偏好续配：用户上一集手动选过版本且本集有多版本时，按词元相似度匹配最贴近的片源重取
            if sourceID.isEmpty,
               let prefLabel = preferredVersionLabel,
               !prefLabel.isEmpty,
               info.versions.count > 1,
               let best = CinemaVersionMatcher.bestMatch(versions: info.versions, preferredLabel: prefLabel),
               best.id != info.source {
                if let matchedInfo = try? await client.get("api/cinema/play/\(urlEsc(id))?source=\(urlEsc(best.id))", as: CinemaPlayInfo.self) {
                    guard playGeneration == gen, authEpoch == epoch else { return }
                    info = matchedInfo
                }
            }
            if fromStart { info.start = 0 }
            if let startOverride, startOverride >= 0 { info.start = startOverride }

            if info.type == "Series" {
                openDetail(itemID: id)
                return
            }
            // 非 115 本地 / Emby 片源后端不返 external，自动回退同源代理流 `/api/cinema/stream/{id}/{source}`。
            if (info.external == nil || info.external?.isEmpty == true),
               !info.source.isEmpty,
               let proxyURL = client.resolveURL("/api/cinema/stream/\(urlEsc(info.id))/\(urlEsc(info.source))") {
                info.external = proxyURL.absoluteString
            }
            guard let ext = info.external, !ext.isEmpty else {
                let msg = info.why.isEmpty ? "暂无可用片源地址" : info.why
                if fromPlayerSwitch {
                    playerController.notifySwitchFailed(message: msg, itemID: id, sourceID: sourceID, startOverride: startOverride)
                } else {
                    showToast(msg, isError: true)
                }
                return
            }
            // Metal gpu-next（libplacebo + libdovi）已原生支持杜比视界 Profile 5 色调映射，直接起播无需外跳弹窗
            playerController.startPlayback(info: info)
        } catch {
            guard playGeneration == gen, authEpoch == epoch else { return }
            let msg = "无法起播：\(error.localizedDescription)"
            if fromPlayerSwitch {
                playerController.notifySwitchFailed(message: msg, itemID: id, sourceID: sourceID, startOverride: startOverride)
            } else {
                showToast(msg, isError: true)
            }
        }
    }

    func playPrimary(card: CinemaCard) {
        playGeneration += 1
        let gen = playGeneration
        let epoch = authEpoch
        if card.type == "Series" {
            Task {
                guard let client else { return }
                if let cached = detailCache[card.id],
                   Date().timeIntervalSince(cached.fetchedAt) < Self.detailCacheTTL,
                   let nextID = cached.detail.next?.id ?? cached.detail.episodes.first?.id {
                    guard playGeneration == gen, authEpoch == epoch else { return }
                    await playItem(id: nextID, expectedGeneration: gen)
                    return
                }
                do {
                    let detail = try await client.get("api/cinema/item/\(urlEsc(card.id))", as: CinemaItemDetail.self)
                    guard playGeneration == gen, authEpoch == epoch else { return }
                    detailCache[card.id] = DetailCacheEntry(detail: detail, fetchedAt: Date())
                    if let nextID = detail.next?.id ?? detail.episodes.first?.id {
                        await playItem(id: nextID, expectedGeneration: gen)
                    } else {
                        openDetail(itemID: card.id)
                    }
                } catch {
                    guard playGeneration == gen, authEpoch == epoch else { return }
                    openDetail(itemID: card.id)
                }
            }
        } else {
            Task { await playItem(id: card.id, expectedGeneration: gen) }
        }
    }

    func handoffExternal(app: String, info: CinemaPlayInfo) {
        guard let ext = info.external, !ext.isEmpty else { return }
        let encoded = ext.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? ext
        let schemeURL: URL?
        switch app.lowercased() {
        case "iina":
            schemeURL = URL(string: "iina://weblink?url=\(encoded)")
        case "infuse":
            schemeURL = URL(string: "infuse://x-callback-url/play?url=\(encoded)")
        default:
            schemeURL = URL(string: ext)
        }
        if let schemeURL {
            #if os(macOS)
            NSWorkspace.shared.open(schemeURL)
            #elseif os(iOS)
            UIApplication.shared.open(schemeURL)
            #endif
            Task {
                try? await client?.postVoid("api/cinema/opened", json: [
                    "id": info.id,
                    "watch": UUID().uuidString,
                    "player": app,
                ])
            }
        }
    }

    // MARK: - 放送表

    // 只应用服务端已核实的集数。追番与看片不延长整张表的有效期。
    private func updateScheduleCounts(_ counts: [String: Int]) {
        guard !counts.isEmpty, var data = schedule, let date = scheduleLoadedAt,
              let client, let me else { return }
        func patch(_ entries: inout [CinemaScheduleItem]) {
            for i in entries.indices {
                if let count = counts[entries[i].embyId] { entries[i].unplayed = count }
            }
        }
        patch(&data.following)
        for i in data.days.indices { patch(&data.days[i].items) }
        guard data != schedule else { return }
        schedule = data
        scheduleCache.save(data, server: client.server.absoluteString, user: me, fetchedAt: date)
    }

    private func clearSchedule() {
        discovery.close()
        discovery = CinemaDiscovery()
        scheduleTask?.cancel()
        scheduleTask = nil
        scheduleCache.clear()
        schedule = nil
        scheduleLoadedAt = nil
        scheduleRetryAfter = nil
        scheduleError = nil
        isLoadingSchedule = false
    }

    @discardableResult
    func ensureScheduleLoaded(forceRefresh: Bool = false) -> Task<Void, Never>? {
        if let scheduleTask { return scheduleTask }
        guard let client, let me else { return nil }
        let now = Date()
        if schedule == nil, let saved = scheduleCache.load(server: client.server.absoluteString, user: me, now: now) {
            schedule = saved.data
            scheduleLoadedAt = saved.fetchedAt
        }
        if !forceRefresh {
            if let retry = scheduleRetryAfter {
                if retry > now { return nil }
            } else if let date = scheduleLoadedAt, schedule?.isComplete == true,
                      CinemaScheduleCache.isFresh(date, now: now) { return nil }
        }
        let epoch = authEpoch
        isLoadingSchedule = true
        scheduleError = nil
        scheduleTask = Task {
            await fetchSchedule(client: client, user: me, epoch: epoch, forceRefresh: forceRefresh)
            if !Task.isCancelled {
                scheduleTask = nil
                isLoadingSchedule = false
            }
        }
        return scheduleTask
    }

    var canSubscribe: Bool {
        schedule?.isComplete == true && scheduleError == nil && !isLoadingSchedule
    }

    private func fetchSchedule(client: CinemaClient, user me: CinemaMe, epoch: Int, forceRefresh: Bool) async {
        func failed(_ message: String) {
            scheduleError = message
            scheduleRetryAfter = Date().addingTimeInterval(300)
        }

        let path = forceRefresh ? "api/cinema/schedule?refresh=1" : "api/cinema/schedule"
        for attempt in 0..<2 {
            guard !Task.isCancelled, authEpoch == epoch else { return }
            do {
                let response = try await client.get(path, as: CinemaScheduleResponse.self)
                guard !Task.isCancelled, authEpoch == epoch else { return }
                guard response.ok else {
                    if attempt == 0 {
                        try? await Task.sleep(for: .milliseconds(600))
                        continue
                    }
                    failed(schedule == nil ? "放送表暂时不可用，请稍后重试。" : "刷新失败，正在显示上次的放送表。")
                    return
                }
                guard !response.days.isEmpty || !response.following.isEmpty else {
                    failed("没有收到本周的放送安排。")
                    return
                }
                guard response.isComplete else {
                    // 部分同步失败时保留原有订阅和未看信息，避免重复追番。
                    if schedule == nil { schedule = response }
                    failed("片库或订阅未同步，暂时无法新增追番。")
                    return
                }
                let fetchedAt = Date()
                schedule = response
                scheduleLoadedAt = fetchedAt
                scheduleRetryAfter = nil
                scheduleCache.save(response, server: client.server.absoluteString, user: me, fetchedAt: fetchedAt)
                return
            } catch {
                guard !Task.isCancelled, authEpoch == epoch, !(error is CancellationError),
                      (error as? URLError)?.code != .cancelled else { return }
                if case let CinemaFailure.http(code, _) = error, [401, 403].contains(code) {
                    clearSchedule()
                    failed("登录状态已失效，请重新登录。")
                    return
                }
                if case CinemaFailure.http(404, _) = error {
                    failed("暂时找不到放送表。")
                    return
                }
                if attempt == 0 {
                    try? await Task.sleep(for: .milliseconds(600))
                    continue
                }
                failed(schedule == nil ? error.localizedDescription : "刷新失败，正在显示上次的放送表。")
            }
        }
    }

    // MARK: - 找片与入库（防连点、直链/裸 hash、已在库分流、定向重试）

    func searchOrResolveMedia(_ input: String) async {
        guard let client else { return }
        let trimmed = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        resolveGeneration += 1
        let gen = resolveGeneration
        ingestQuery = trimmed
        isSearchingSources = true
        ingestStatusBanner = nil
        ingestBannerIsError = false
        mediaResolve = nil
        mediaSources = nil
        pendingRetryID = nil
        pendingRetryKind = nil
        defer {
            if resolveGeneration == gen { isSearchingSources = false }
        }

        do {
            if Self.isDirectMediaLink(trimmed) {
                let res = try await client.post("api/cinema/media/resolve", json: ["input": trimmed], as: CinemaMediaResolveResponse.self)
                guard resolveGeneration == gen else { return }
                mediaResolve = res
                if let preview = res.sourcesPreview {
                    mediaSources = preview
                }
                if res.inLibrary == true, let foundTitle = res.title ?? res.query, !foundTitle.isEmpty {
                    ingestStatusBanner = "《\(foundTitle)》已在片库中"
                    showToast("《\(foundTitle)》已在片库中", actionLabel: "去片库看") { [weak self] in
                        guard let self else { return }
                        self.selectSection(.continueWatching)
                        self.scheduleSearch(foundTitle)
                    }
                } else if let err = res.error, !err.isEmpty, !res.ok {
                    ingestStatusBanner = err
                    ingestBannerIsError = true
                } else if let msg = res.message ?? res.hint, !msg.isEmpty {
                    ingestStatusBanner = msg
                }
                await loadMediaJobs(refresh: true, silent: true)
            } else {
                var comps = URLComponents()
                comps.queryItems = [URLQueryItem(name: "q", value: trimmed), URLQueryItem(name: "limit", value: "12")]
                let qs = comps.percentEncodedQuery.map { "?\($0)" } ?? ""
                let res = try await client.get("api/cinema/media/sources\(qs)", as: CinemaMediaSourcesResponse.self, owner: true)
                guard resolveGeneration == gen else { return }
                mediaSources = res
                if !res.ok, let err = res.error, !err.isEmpty {
                    ingestStatusBanner = err
                    ingestBannerIsError = true
                }
            }
        } catch {
            guard resolveGeneration == gen else { return }
            ingestStatusBanner = "找片失败：\(error.localizedDescription)"
            ingestBannerIsError = true
            showToast("找片失败：\(error.localizedDescription)", isError: true)
        }
    }

    @discardableResult
    func saveMediaCandidate(title: String, pick: Int) async -> Bool {
        guard let client, savingPick == nil else { return false }
        savingPick = pick
        defer { savingPick = nil }
        do {
            let res = try await client.post("api/cinema/media/save", json: ["title": title, "pick": pick], as: CinemaMediaActionReceipt.self)
            if res.ok == false {
                let err = res.error ?? "提交下载失败"
                ingestStatusBanner = err
                ingestBannerIsError = true
                showToast(err, isError: true)
                return false
            } else {
                let msg = res.hint ?? res.message ?? "已提交下载任务，正在跟踪离线与入库进度"
                ingestStatusBanner = msg
                ingestBannerIsError = false
                showToast(msg)
                await loadMediaJobs(refresh: true, silent: true)
                return true
            }
        } catch {
            let err = "提交下载失败：\(error.localizedDescription)"
            ingestStatusBanner = err
            ingestBannerIsError = true
            showToast(err, isError: true)
            return false
        }
    }

    func loadMediaJobs(refresh: Bool = false, silent: Bool = false) async {
        guard let client else { return }
        if !silent { isLoadingJobs = true }
        defer { if !silent { isLoadingJobs = false } }
        let path = refresh ? "api/cinema/media/jobs?refresh=1" : "api/cinema/media/jobs?fast=1"
        do {
            var result = try await client.get(path, as: CinemaMediaJobsResponse.self, owner: true)
            guard self.client === client, !Task.isCancelled else { return }
            if !refresh, let previous = mediaJobs {
                result.offlineTasks = previous.offlineTasks
                result.offlineError = previous.offlineError
                if result.refresh == nil {
                    result.refresh = previous.refresh
                }
            }
            mediaJobs = result
            discovery.syncJobs(result.jobs)
        } catch {
            if !silent {
                showToast("读取任务列表失败：\(error.localizedDescription)", isError: true)
            }
        }
    }

    func stopDiscovery(_ job: CinemaMediaJob) async {
        guard let client, ["queued", "waiting"].contains(job.status) else { return }
        do {
            let result = try await client.post("api/cinema/discover/cancel/\(job.id)", json: [:], as: CinemaMediaActionReceipt.self)
            guard self.client === client else { return }
            if result.ok != true { showToast("任务已开始处理，正在核对进度") }
            await loadMediaJobs(silent: true)
        } catch {
            showToast("未确认是否停止，请刷新任务", isError: true)
        }
    }

    func triggerIngest(refreshOnly: Bool = false, retryID: Int? = nil, retryKind: String? = nil) async {
        guard let client, !isRunningIngest else { return }
        isRunningIngest = true
        defer { isRunningIngest = false }
        do {
            var payload: [String: Any] = [:]
            if let retryID {
                payload["retry_id"] = retryID
            } else if let retryKind {
                payload["retry"] = retryKind
            } else if refreshOnly {
                payload["refresh_only"] = true
            } else {
                payload["title"] = ingestQuery
            }
            let res = try await client.post("api/cinema/media/ingest", json: payload, as: CinemaMediaActionReceipt.self)
            let ok = res.ok != false
            let msg = ok ? (res.message ?? "已触发整理与片库刷新") : (res.error ?? res.message ?? "整理未完成")
            ingestStatusBanner = msg
            ingestBannerIsError = !ok
            pendingRetryID = res.retryId
            pendingRetryKind = res.retry
            showToast(msg, isError: !ok)
            await loadMediaJobs(refresh: true, silent: true)
            if ok { await loadHome(preserveLibrary: true) }
        } catch {
            ingestStatusBanner = "整理失败：\(error.localizedDescription)"
            ingestBannerIsError = true
            showToast("整理失败：\(error.localizedDescription)", isError: true)
        }
    }

    // MARK: - 深度链接（hkcinema:// 与 hakoniwa://space/cinema?...）

    private func consumePendingDeepLinkIfNeeded() {
        guard isSignedIn, let pending = pendingDeepLink else { return }
        pendingDeepLink = nil
        handleDeepLink(pending)
    }

    func handleDeepLink(_ url: URL) {
        // 冷启动链接可能先于登录恢复：缓存待恢复登录后继续执行，不丢弃 play/item 参数。
        guard isSignedIn else {
            pendingDeepLink = url
            if client != nil, url.scheme == "hkcinema", ["schedule", "discover"].contains(url.host?.lowercased() ?? ""),
               url.query == nil {
                activeSection = url.host?.lowercased() == "schedule" ? .schedule : .discover
            }
            return
        }
        guard let comps = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return }
        // 逐项写入防重复 query 参数触发 Dictionary(uniqueKeysWithValues:) 崩溃
        var map: [String: String] = [:]
        for it in comps.queryItems ?? [] {
            if let v = it.value, !v.isEmpty {
                map[it.name.lowercased()] = v
            }
        }
        if let playID = map["play"] {
            Task { await playItem(id: playID, sourceID: map["source"] ?? "") }
            return
        }
        if let itemID = map["item"] {
            openDetail(itemID: itemID)
            return
        }
        if let bring = map["bring"] {
            selectSection(.ingest)
            Task { await searchOrResolveMedia(bring) }
            return
        }
        if let q = map["q"] {
            selectSection(.continueWatching)
            scheduleSearch(q)
            submitSearchImmediately()
            return
        }
        // 支持 hkcinema://play/<id> 或 hkcinema://item/<id>
        let host = (comps.host ?? "").lowercased()
        let pathID = comps.path.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        if host == "play", !pathID.isEmpty {
            Task { await playItem(id: pathID) }
        } else if host == "item", !pathID.isEmpty {
            openDetail(itemID: pathID)
        } else if host == "discover" {
            selectSection(.discover)
        } else if host == "schedule" {
            discovery.archiveOpen = false
            selectSection(.schedule)
        } else if host == "ingest" {
            selectSection(.ingest)
        }
    }

    // MARK: - 问虹夏共赏上下文

    func openAskNijika(itemID: String, title: String, subtitle: String = "", summary: String = "", prefill: String = "") {
        hasExplicitNijikaContext = true
        nijikaContext = CinemaNijikaContext(
            itemID: itemID,
            title: title,
            subtitle: subtitle,
            summary: summary,
            prefill: prefill
        )
        showNijikaDrawer = true
        #if os(macOS)
        NSApp.activate(ignoringOtherApps: true)
        #endif
    }

    func moveWallFocus(delta: Int, cards: [CinemaCard]) {
        guard !cards.isEmpty else { focusedWallCardID = nil; return }
        if let cur = focusedWallCardID, let idx = cards.firstIndex(where: { $0.id == cur }) {
            let next = max(0, min(cards.count - 1, idx + delta))
            focusedWallCardID = cards[next].id
            heroCard = cards[next]
        } else {
            let start = delta >= 0 ? 0 : max(0, cards.count - 1)
            focusedWallCardID = cards[start].id
            heroCard = cards[start]
        }
    }

    private func flushPendingProgressIfNeeded(client: CinemaClient, epoch: Int) {
        let server = serverURL
        guard !CinemaPendingProgressStore.shared.entries(forServer: server).isEmpty else { return }
        Task(priority: .utility) { [weak self] in
            let synced = await CinemaPendingProgressStore.shared.flush(using: client, server: server)
            guard synced > 0, let self, self.authEpoch == epoch else { return }
            await self.loadHome(preserveLibrary: true)
        }
    }

    private func urlEsc(_ s: String) -> String {
        CinemaPlaybackPolicy.escapePathSegment(s)
    }
}

/// 对照 tsukimi 跨集版本偏好续配：按分辨率/编码/字幕词元重叠度选出最贴近上一集偏好的片源版本。
enum CinemaVersionMatcher {
    static func bestMatch(versions: [CinemaVersionMeta], preferredLabel: String) -> CinemaVersionMeta? {
        let targetTokens = tokenize(preferredLabel)
        guard !targetTokens.isEmpty else { return nil }
        var best: (version: CinemaVersionMeta, score: Double)?
        for v in versions {
            let candidateTokens = tokenize(v.label.isEmpty ? v.name : v.label)
            guard !candidateTokens.isEmpty else { continue }
            let overlap = Double(targetTokens.intersection(candidateTokens).count)
            let union = Double(targetTokens.union(candidateTokens).count)
            let score = union > 0 ? overlap / union : 0
            if score > 0.25, best == nil || score > best!.score {
                best = (v, score)
            }
        }
        return best?.version
    }

    private static func tokenize(_ text: String) -> Set<String> {
        let lower = text.lowercased()
        let parts = lower.components(separatedBy: CharacterSet.alphanumerics.inverted).filter { !$0.isEmpty }
        return Set(parts)
    }
}
