import Foundation
import Observation

enum ExploreKind: String, CaseIterable, Codable {
    case movie, tv, anime
    var label: String {
        switch self {
        case .movie: "电影"
        case .tv: "电视剧"
        case .anime: "动画"
        }
    }
}

enum ExploreSortOrder: String, CaseIterable, Identifiable, Hashable {
    case hot
    case ratingDesc
    case ratingAsc
    case dateDesc
    case dateAsc

    var id: String { rawValue }
    var label: String {
        switch self {
        case .hot: "热门"
        case .ratingDesc: "高分"
        case .ratingAsc: "评分升序"
        case .dateDesc: "最新"
        case .dateAsc: "日期升序"
        }
    }

    /// 仅展示后端真实支持、且对全库浏览有意义的排序项（杜绝 Bangumi 逐页倒序与 TMDB 1900 年默片/烂片升序）。
    static func available(for source: ExploreKind, archive: Bool) -> [ExploreSortOrder] {
        switch source {
        case .movie, .tv:
            return [.hot, .ratingDesc, .dateDesc]
        case .anime:
            return archive ? [.hot, .ratingDesc, .dateDesc] : [.hot, .ratingDesc]
        }
    }

    /// 后端 `/api/cinema/discover?sort=` 参数值。
    var apiValue: String {
        switch self {
        case .hot: "hot"
        case .ratingDesc: "rated"
        case .ratingAsc: "rating_asc"
        case .dateDesc: "date_desc"
        case .dateAsc: "date_asc"
        }
    }

    var usesRatedPool: Bool { self == .ratingDesc || self == .ratingAsc }
}

struct Filmography: Codable {
    let id: Int
    let name, image, bio: String
    var works: [ExploreTitle]
}

struct ExplorePerson: Codable {
    var id: Int?
    let name, role, image: String
}

struct ExploreEpisodeRating: Codable, Equatable, Hashable {
    let season: Int
    let episode: Int
    let score: Double
    let votes: Int
    var imdbId: String?
}

struct ExploreEpisodeBuzz: Codable, Equatable, Hashable {
    let episode: Int
    let comments: Int
    let hot: Bool
}

struct ExploreSeason: Codable {
    let number, count: Int
    let date: String
    var existing: [Int]?
    var edition: String?
    var ongoing: Bool?
    var avgScore: Double?
    var canSave: Bool { ongoing != true && count > 0 && existing?.isEmpty != false }
    var complete: Bool {
        guard ongoing != true, count > 0, count <= 20000, let existing, existing.count >= count else { return false }
        return Set(existing).isSuperset(of: 1...count)
    }
}

struct MovieSupplement: Codable {
    var synopsis, subject: String?
    var pubdate, country, language, writer, movieDuration: [String]?
}

struct DetailSupplement: Decodable {
    let id: Int
    let kind: ExploreKind
    let supplement: MovieSupplement?
}

struct ExploreTitle: Codable, Identifiable {
    let kind: ExploreKind
    let id: Int
    let title: String
    var original: String?
    var date: String?
    var score: Double?
    var votes: Int?
    var poster: String?
    var backdrop: String?
    var minutes: Int?
    var regions: [String]?
    var language, tagline: String?
    var supplement: MovieSupplement?
    var overview: String?
    var roles: [String]?
    var people: [ExplorePerson]?
    var genres: [String]?
    var seasons: [ExploreSeason]?
    var tmdbId: Int?
    var targetKind: String?
    var embyId: String?
    var blocked: String?
    var relatedId: Int?
    var relatedTitle: String?
    var platform: String?
    var count: Int?
    var imdbId: String?
    var imdbScore: Double?
    var imdbVotes: Int?
    var douban: DoubanRating?
    var episodeRatings: [ExploreEpisodeRating]?
    var episodeBuzz: [ExploreEpisodeBuzz]?

    var usesIMDb: Bool {
        guard kind != .anime, let imdbScore, imdbScore > 0, imdbScore <= 10 else { return false }
        return (imdbVotes ?? 0) > 0
    }
    var ratingCount: Int? { usesIMDb ? imdbVotes : (kind == .anime && scoreLabel != nil ? votes : nil) }

    var path: String { "api/cinema/discover/\(kind.rawValue)/\(id)" }
    var scoreLabel: String? {
        if usesIMDb, let imdbScore { return String(format: "IMDb %.1f", imdbScore) }
        guard kind == .anime, let score, score > 0, score <= 10 else { return nil }
        return String(format: "★ %.1f", score)
    }
    var year: String { String((date ?? "").prefix(4)) }
    var meta: String {
        [year, platform ?? kind.label, scoreLabel ?? ""].filter { !$0.isEmpty }.joined(separator: "   ·   ")
    }
    var scheduleEntry: CinemaScheduleItem {
        CinemaScheduleItem(bgmId: kind == .anime ? id : nil, name: title, nameJp: original ?? "", airDate: date ?? "",
                           score: kind == .anime ? score : nil, poster: poster, weekdayLabel: "订阅",
                           inLibrary: embyId != nil, embyId: embyId ?? "", subscribed: true)
    }
}

struct ExploreFilter: Hashable {
    var kind: ExploreKind = .movie
    var rated = false
    var sort: ExploreSortOrder = .hot
    var year = 0
    var quarter = 0
    var query = ""
    var genre = ""
    var country = ""
    var language = ""
    var decade = 0
    var animationMovie = false

    var effectiveSort: ExploreSortOrder {
        if sort != .hot { return sort }
        return rated ? .ratingDesc : .hot
    }

    var localizedAnime: Bool { kind == .anime && !language.isEmpty && query.isEmpty }
    var source: ExploreKind { localizedAnime ? (animationMovie ? .movie : .tv) : kind }
    var filtered: Bool { !genre.isEmpty || !country.isEmpty || !language.isEmpty || decade != 0 || year != 0 }

    mutating func changeAnimationSource(language: String, movie: Bool) {
        let old = source
        self.language = language
        animationMovie = movie
        guard old != source else { return }
        let mappings = [
            ("喜剧", "35", "35"), ("科幻", "878", "10765"), ("奇幻", "14", "10765"),
            ("悬疑", "9648", "9648"), ("冒险", "12", "10759"), ("战斗", "28", "10759"),
            ("恋爱", "10749", ""), ("音乐", "10402", ""), ("历史", "36", "")
        ]
        func code(_ entry: (String, String, String), _ kind: ExploreKind) -> String {
            switch kind {
            case .anime: entry.0
            case .movie: entry.1
            case .tv: entry.2
            }
        }
        if !genre.isEmpty, let entry = mappings.first(where: { code($0, old) == genre }) {
            genre = code(entry, source)
        } else if old == .anime || source == .anime || !["18","80","99","10751","37"].contains(genre) {
            genre = ""
        }
        if source == .anime && !["CN","JP","KR","US","GB","FR","CA"].contains(country) { country = "" }
    }

    mutating func resetFacets() {
        genre = ""
        country = ""
        language = ""
        year = 0
        quarter = 0
        decade = 0
        animationMovie = false
    }

    static var previousQuarter: Self {
        let date = Calendar.current.date(byAdding: .month, value: -3, to: Date()) ?? Date()
        return Self(kind: .anime, year: Calendar.current.component(.year, from: date),
                    quarter: (Calendar.current.component(.month, from: date) - 1) / 3 + 1)
    }

    func path(_ page: Int, fresh: Bool) -> String {
        var parts = URLComponents()
        parts.path = "api/cinema/discover"
        parts.queryItems = [
            .init(name: "kind", value: source.rawValue), .init(name: "sort", value: effectiveSort.apiValue),
            .init(name: "year", value: String(year)), .init(name: "quarter", value: String(quarter)),
            .init(name: "page", value: String(page)), .init(name: "q", value: query)
        ]
        if query.isEmpty {
            for (key, value) in [("genre", genre), ("country", country), ("language", language),
                                 ("decade", decade == 0 ? "" : String(decade)), ("animation", localizedAnime ? "1" : "")] where !value.isEmpty {
                parts.queryItems?.append(.init(name: key, value: value))
            }
        }
        if fresh { parts.queryItems?.append(.init(name: "refresh", value: "1")) }
        return parts.string!.replacingOccurrences(of: "+", with: "%2B")
    }
}

struct ExplorePage: Codable {
    var items: [ExploreTitle]
    var more: Bool
    var lastPage: Int?
}

struct ExploreReceipt: Decodable {
    let ok: Bool
    let status: String
    let message: String
    var jobId: Int? = nil
    var stop: Bool { ok || ["pending", "unconfirmed"].contains(status) }
}

@MainActor @Observable
final class ExploreShelf {
    var filter: ExploreFilter
    var sortOrder: ExploreSortOrder = .hot
    var draft = ""
    var items: [ExploreTitle] = []
    var more = false
    var loading = false
    var error: String?
    var feature = 0

    /// 保持服务端真实分页顺序，绝不在加载第 N+1 页时在客户端全量重排导致整面海报跳动。
    func displayedItems(using discovery: CinemaDiscovery) -> [ExploreTitle] {
        items
    }
    @ObservationIgnored private var page = 0
    @ObservationIgnored private var loaded: ExploreFilter?
    @ObservationIgnored private var loadedAt = Date.distantPast
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private var cache: [ExploreFilter: (ExplorePage, Date)] = [:]

    @ObservationIgnored private var preloads: [ExploreFilter: Task<ExplorePage, Error>] = [:]
    @ObservationIgnored private var warmed = false

    init(filter: ExploreFilter) { self.filter = filter }

    // Only public charts, never searches, library data, account info or playback URLs.
    private struct Snapshot: Codable {
        let page: ExplorePage
        let date: Date
    }

    private func file(_ key: ExploreFilter, _ client: CinemaClient) -> URL? {
        guard client.server.scheme == "https", key.query.isEmpty else { return nil }
        let suffix = key.filtered ? "-\(key.source.rawValue)-\(key.genre)-\(key.country)-\(key.language)-\(key.year)-\(key.quarter)-\(key.decade)" : ""
        let name = "ratings-" + (client.server.host ?? "local") + "-" + key.kind.rawValue + "-" + key.effectiveSort.apiValue
        return URL.cachesDirectory.appending(path: "HakoniwaCinema/Charts").appending(path: name + suffix + ".json")
    }

    private nonisolated static func readSnapshotFromDisk(url: URL, expectedSource: ExploreKind) -> (ExplorePage, Date)? {
        guard let bytes = try? Data(contentsOf: url),
              let snap = try? JSONDecoder().decode(Snapshot.self, from: bytes),
              (0...86400).contains(Date().timeIntervalSince(snap.date)),
              snap.page.items.allSatisfy({ $0.kind == expectedSource }) else { return nil }
        return (snap.page, snap.date)
    }

    private func restore(_ key: ExploreFilter, _ client: CinemaClient) {
        guard cache[key] == nil, let path = file(key, client),
              let hit = Self.readSnapshotFromDisk(url: path, expectedSource: key.source) else { return }
        cache[key] = hit
    }

    private func restoreAsync(_ key: ExploreFilter, _ client: CinemaClient) async {
        guard cache[key] == nil, let path = file(key, client) else { return }
        let expected = key.source
        if let hit = await Task.detached(priority: .utility, operation: {
            Self.readSnapshotFromDisk(url: path, expectedSource: expected)
        }).value, cache[key] == nil {
            cache[key] = hit
        }
    }

    private static let chartWriter = DispatchQueue(label: "cinema.charts", qos: .utility)

    private func remember(_ result: ExplorePage, key: ExploreFilter, client: CinemaClient, at date: Date) {
        if cache.count >= 12, let oldest = cache.min(by: { $0.value.1 < $1.value.1 }) { cache[oldest.key] = nil }
        cache[key] = (result, date)
        guard let url = file(key, client) else { return }
        let snap = Snapshot(page: result, date: date)
        Self.chartWriter.async {
            try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try? JSONEncoder().encode(snap).write(to: url, options: .atomic)
            guard result.lastPage == 1 else { return }
            let files = (try? FileManager.default.contentsOfDirectory(at: url.deletingLastPathComponent(),
                includingPropertiesForKeys: [.contentModificationDateKey])) ?? []
            for file in files where file.pathExtension == "json" {
                if let modified = try? file.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate,
                   Date().timeIntervalSince(modified) > 86400 { try? FileManager.default.removeItem(at: file) }
            }
        }
    }

    func warmCharts(_ client: CinemaClient) {
        guard !warmed, client.server.scheme == "https" else { return }
        warmed = true
        // 对齐 DiscoveryView 选定「评分降序」时构造的 ExploreFilter(kind:, rated: true, sort: .ratingDesc)，避免 Hashable key 失配导致 100% 未命中
        let warmKeys: [ExploreFilter] = ExploreKind.allCases.flatMap { kind in
            [
                ExploreFilter(kind: kind, rated: false, sort: .hot),
                ExploreFilter(kind: kind, rated: true, sort: .ratingDesc),
            ]
        }
        Task(priority: .utility) { [weak self] in
            guard let self else { return }
            for key in warmKeys {
                await self.restoreAsync(key, client)
            }
            // 串行温柔预热未命中的公共榜单，避免与冷启动首屏并发争抢连接
            for key in warmKeys {
                if self.loaded == key || Date().timeIntervalSince(self.cache[key]?.1 ?? .distantPast) < 10800 { continue }
                let task = Task { try await client.get(key.path(1, fresh: false), as: ExplorePage.self) }
                self.preloads[key] = task
                if let result = try? await task.value, self.loaded != key, !result.items.isEmpty {
                    self.remember(result, key: key, client: client, at: Date())
                }
                self.preloads[key] = nil
            }
        }
    }

    // Persist the first three pages. Append each response immediately, independently of artwork.
    private var targetPage = 0
    @ObservationIgnored private var ratingWorker: Task<Void, Never>?
    @ObservationIgnored private var queued: [Int] = []

    struct Scores: Decodable {
        struct Row: Decodable {
            let imdbId: String?
            let imdbScore: Double?
            let imdbVotes: Int?
            let douban: DoubanRating?
        }
        let rows: [String: Row]
    }

    // Keep paging independent of external lookups. Small groups let the first row update early.
    func prepareScores(_ cards: [ExploreTitle], client: CinemaClient) {
        let key = filter
        guard key.source != .anime else { return }
        queued += cards.filter { $0.imdbId == nil }.map(\.id)
        guard !queued.isEmpty, ratingWorker == nil else { return }
        ratingWorker = Task { [weak self] in
            guard let self else { return }
            defer { if !Task.isCancelled { ratingWorker = nil } }
            while !queued.isEmpty && key == filter && !Task.isCancelled {
                // 对齐后端 cinema_ratings.batch 单次 20 条上限，把单页 5 趟串行请求合并为 1 趟，大幅砍掉 SSH+podman 冷启次数
                let ids = Array(queued.prefix(20))
                queued.removeFirst(ids.count)
                let keys = ids.map { "\(key.source.rawValue):\($0)" }
                let path = "api/cinema/ratings?keys=" + keys.joined(separator: ",")
                guard let response = try? await client.get(path, as: Scores.self) else { continue }
                guard key == filter, !Task.isCancelled else { return }
                for (id, token) in zip(ids, keys) {
                    guard let row = response.rows[token], let imdb = row.imdbId,
                          let index = items.firstIndex(where: { $0.id == id }) else { continue }
                    var card = items[index]
                    card.imdbId = imdb
                    card.imdbScore = row.imdbScore
                    card.imdbVotes = row.imdbVotes
                    if row.douban?.imdbId == imdb { card.douban = row.douban }
                    items[index] = card
                }
                if let (snap, date) = cache[key] {
                    let updated = ExplorePage(items: Array(items.prefix(snap.items.count)), more: snap.more,
                                              lastPage: snap.lastPage)
                    remember(updated, key: key, client: client, at: date)
                }
            }
        }
    }

    func start(_ client: CinemaClient?, fresh: Bool = false) async {
        let key = filter
        targetPage = 3
        await load(client, fresh: fresh)
        guard key == filter else { return }
        await fill(client)
    }

    func nearEnd(_ id: Int, client: CinemaClient?) async {
        guard loaded == filter, items.suffix(12).contains(where: { $0.id == id }) else { return }
        targetPage = max(targetPage, page + 2)
        await fill(client)
    }

    func retry(_ client: CinemaClient?) async {
        if page == 0 || !more { await start(client, fresh: true); return }
        error = nil
        targetPage = max(targetPage, page + 1)
        await fill(client)
    }

    func fill(_ client: CinemaClient?) async {
        guard client != nil else { return }
        let key = filter
        while loaded == key && filter == key && !loading && more && error == nil && page < targetPage && !Task.isCancelled {
            let previous = page
            await load(client, next: true)
            if previous == page { return }
            await Task.yield()
        }
    }

    func load(_ client: CinemaClient?, next: Bool = false, fresh: Bool = false) async {
        guard let client else { return }
        let key = filter
        if next && (!more || loading || loaded != key) { return }
        if !next && !fresh && loaded == key && (loading || Date().timeIntervalSince(loadedAt) < 10800) { return }
        generation += 1
        let batch = generation
        error = nil
        if loaded != key || !next {
            ratingWorker?.cancel()
            ratingWorker = nil
            queued.removeAll()
        }
        if loaded != key {
            loaded = key
            items = []
            page = 0
            feature = 0
            loadedAt = .distantPast
            more = false
            restore(key, client)
            if !fresh, let hit = cache[key] {
                items = hit.0.items
                more = hit.0.more
                loadedAt = hit.1
                page = hit.0.lastPage ?? 1
                loading = false
                if Date().timeIntervalSince(hit.1) < 10800 {
                    if client.server.scheme == "https" { prepareScores(items, client: client) }
                    return
                }
            }
        }
        loading = true
        defer { if batch == generation { loading = false } }
        let number = next ? page + 1 : 1
        do {
            let result: ExplorePage
            if !fresh, !next, let task = preloads[key] {
                result = try await task.value
            } else {
                result = try await client.get(key.path(number, fresh: fresh), as: ExplorePage.self)
            }
            guard batch == generation, key == filter, !Task.isCancelled else { return }
            var ids = Set(next ? items.map(\.id) : [])
            let added = result.items.filter { $0.kind == key.source && ids.insert($0.id).inserted }
            if next {
                items += added
            } else {
                feature = 0
                items = added
                loadedAt = Date()
            }
            if number <= 3 {
                remember(ExplorePage(items: items, more: result.more, lastPage: number), key: key, client: client, at: loadedAt)
            }
            page = number
            more = result.more
            if client.server.scheme == "https" { prepareScores(added, client: client) }
        } catch {
            guard batch == generation, key == filter, !Task.isCancelled else { return }
            self.error = error.localizedDescription
        }
    }
}

@MainActor @Observable
final class CinemaDiscovery {
    let explore = ExploreShelf(filter: .init())
    let archive = ExploreShelf(filter: .previousQuarter)
    var archiveOpen = false
    var selected: ExploreTitle?
    var details: ExploreTitle?
    var season = 0
    var loading = false
    var error: String?
    var pending = Set<String>()
    var receipts: [String: ExploreReceipt] = [:]
    @ObservationIgnored private var recent: [String: (ExploreTitle, Date)] = [:]
    @ObservationIgnored private var profileTask: Task<Void, Never>?
    @ObservationIgnored private var detailTask: Task<Void, Never>?
    @ObservationIgnored private var generation = 0

    var person: ExplorePerson?
    var personPath = ""
    private var history: [(ExploreTitle, Int, ExplorePerson, String, String, String, String?)] = []
    var workFilter = "全部"
    var workSort = "推荐"
    var anchor: String?
    @ObservationIgnored private var profiles: [String: Filmography] = [:]
    private static let diskWriter = DispatchQueue(label: "cinema.discovery.disk", qos: .utility)

    private struct DiskEntry<Value: Codable>: Codable {
        let value: Value
        let savedAt: Date
    }

    private func diskFile(_ bucket: String, key: String, client: CinemaClient) -> URL? {
        guard client.server.scheme == "https" else { return nil }
        let host = (client.server.host ?? "local").replacingOccurrences(of: "[^A-Za-z0-9._-]", with: "_", options: .regularExpression)
        let safe = key.replacingOccurrences(of: "[^A-Za-z0-9._-]", with: "_", options: .regularExpression)
        return URL.cachesDirectory.appending(path: "HakoniwaCinema/Discovery/\(host)/\(bucket)/\(safe).json")
    }

    private nonisolated static func readDiskSync<Value: Codable & Sendable>(url: URL, maxAge: TimeInterval) -> (Value, Date)? {
        guard let bytes = try? Data(contentsOf: url),
              let entry = try? JSONDecoder().decode(DiskEntry<Value>.self, from: bytes),
              (0...maxAge).contains(Date().timeIntervalSince(entry.savedAt)) else { return nil }
        return (entry.value, entry.savedAt)
    }

    private func readDiskAsync<Value: Codable & Sendable>(_ bucket: String, key: String, client: CinemaClient, maxAge: TimeInterval) async -> (Value, Date)? {
        guard let url = diskFile(bucket, key: key, client: client) else { return nil }
        return await Task.detached(priority: .utility) {
            Self.readDiskSync(url: url, maxAge: maxAge)
        }.value
    }

    private func writeDisk<Value: Codable>(_ value: Value, bucket: String, key: String, client: CinemaClient, savedAt: Date = Date()) {
        guard let url = diskFile(bucket, key: key, client: client) else { return }
        let entry = DiskEntry(value: value, savedAt: savedAt)
        Self.diskWriter.async {
            try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            if let bytes = try? JSONEncoder().encode(entry) {
                try? bytes.write(to: url, options: .atomic)
            }
        }
    }

    func show(_ who: ExplorePerson, anime: Bool) {
        guard let id = who.id, id > 0 else { return }
        personPath = "api/cinema/discover/" + (anime ? "voice/" : "person/") + String(id)
        person = who
        workFilter = "全部"
        workSort = "推荐"
        anchor = nil
    }

    func visit(_ work: ExploreTitle, client: CinemaClient?) {
        guard client != nil else { return }
        if let title = details ?? selected, let person {
            history.append((title, season, person, personPath, workFilter, workSort, work.path))
            if history.count > 30 { history.removeFirst() }
        }
        open(work, client: client)
    }

    func back(client: CinemaClient?) {
        if person != nil { person = nil; return }
        guard let (title, number, who, path, filter, sort, position) = history.popLast() else { close(); return }
        open(title, client: client)
        season = number
        personPath = path
        person = who
        workFilter = filter
        workSort = sort
        anchor = position
    }

    func profile(_ path: String, client: CinemaClient) async throws -> Filmography {
        if let hit = profiles[path] { return hit }
        if let (disk, _) = await readDiskAsync("profiles", key: path, client: client, maxAge: 14 * 86400) as (Filmography, Date)? {
            profiles[path] = disk
            return disk
        }
        let result = try await client.get(path, as: Filmography.self)
        guard path.hasSuffix("/" + String(result.id)) else { throw CinemaFailure.decode("人物编号不一致") }
        if profiles.count >= 30 { profiles.removeAll() }
        profiles[path] = result
        writeDisk(result, bucket: "profiles", key: path, client: client)
        return result
    }

    func fillScores(_ works: [ExploreTitle], client: CinemaClient) async {
        let keys = works.filter { $0.kind != .anime && rated($0).imdbId == nil }.map { "\($0.kind.rawValue):\($0.id)" }
        guard !keys.isEmpty, let response = try? await client.get("api/cinema/ratings?keys=" + keys.joined(separator: ","), as: ExploreShelf.Scores.self) else { return }
        for var work in works {
            guard let row = response.rows["\(work.kind.rawValue):\(work.id)"], let id = row.imdbId else { continue }
            work.imdbId = id
            work.imdbScore = row.imdbScore
            work.imdbVotes = row.imdbVotes
            work.douban = row.douban
            ratedTitles[work.path] = work
        }
    }

    func close() {
        history.removeAll()
        resetTitle()
    }

    private func resetTitle() {
        person = nil
        generation += 1
        detailTask?.cancel()
        profileTask?.cancel()
        selected = nil
        details = nil
        error = nil
        loading = false
    }

    @ObservationIgnored private var lookAhead: [String: Task<ExploreTitle, Error>] = [:]

    private(set) var douban: [String: DoubanRating] = [:]
    @ObservationIgnored private var ratingRequests = Set<String>()

    func loadDouban(_ id: String, client: CinemaClient?) async {
        guard let client, id.range(of: #"^tt[0-9]{7,9}$"#, options: .regularExpression) != nil,
              douban[id] == nil else { return }
        guard ratingRequests.insert(id).inserted else { return }
        defer { ratingRequests.remove(id) }
        if let (disk, _) = await readDiskAsync("douban", key: id, client: client, maxAge: 14 * 86400) as (DoubanRating, Date)?,
           disk.imdbId == id, disk.label != nil {
            douban[id] = disk
            return
        }
        let request = Task { try await client.get("api/cinema/douban/" + id, as: DoubanRating.self) }
        guard let row = try? await request.value, row.imdbId == id, row.label != nil else { return }
        douban[id] = row
        writeDisk(row, bucket: "douban", key: id, client: client)
    }

    /// 片库海报墙批量预热豆瓣评分（通过已有 `/api/cinema/ratings?keys=tt...` 一次最多 20 部，不阻塞首屏）。
    func loadDoubanBatch(_ ids: [String], client: CinemaClient?) async -> [String: DoubanRating] {
        guard let client else { return [:] }
        var resolved: [String: DoubanRating] = [:]
        var toFetch: [String] = []
        var seen = Set<String>()
        for id in ids where id.hasPrefix("tt") && seen.insert(id).inserted {
            if let hit = douban[id], hit.imdbId == id, hit.label != nil {
                resolved[id] = hit
                continue
            }
            if let (disk, _) = await readDiskAsync("douban", key: id, client: client, maxAge: 14 * 86400) as (DoubanRating, Date)?,
               disk.imdbId == id, disk.label != nil {
                douban[id] = disk
                resolved[id] = disk
                continue
            }
            toFetch.append(id)
        }
        struct BatchRow: Decodable {
            let imdbId: String?
            let douban: DoubanRating?
        }
        struct BatchPayload: Decodable { let rows: [String: BatchRow] }
        for chunkStart in stride(from: 0, to: toFetch.count, by: 20) {
            let batch = Array(toFetch[chunkStart..<min(toFetch.count, chunkStart + 20)])
            guard let query = batch.joined(separator: ",").addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed),
                  let res = try? await client.get("api/cinema/ratings?keys=" + query, as: BatchPayload.self) else {
                continue
            }
            for (k, row) in res.rows {
                if let db = row.douban, db.imdbId == k, db.label != nil {
                    douban[k] = db
                    resolved[k] = db
                    writeDisk(db, bucket: "douban", key: k, client: client)
                }
            }
        }
        return resolved
    }

    private var ratedTitles: [String: ExploreTitle] = [:]

    func rated(_ item: ExploreTitle) -> ExploreTitle {
        guard let rating = ratedTitles[item.path] else { return item }
        var result = item
        if let id = rating.imdbId, item.imdbId != nil && item.imdbId != id { return item }
        result.imdbId = rating.imdbId ?? item.imdbId
        if rating.usesIMDb {
            result.imdbScore = rating.imdbScore
            result.imdbVotes = rating.imdbVotes
        }
        result.douban = rating.douban ?? item.douban
        return result
    }

    private func remember(_ row: ExploreTitle) {
        if row.usesIMDb || row.imdbId != nil {
            if ratedTitles.count >= 500 { ratedTitles.removeAll(keepingCapacity: true) }
            ratedTitles[row.path] = ExploreTitle(kind: row.kind, id: row.id, title: row.title,
                                               imdbId: row.imdbId, imdbScore: row.imdbScore, imdbVotes: row.imdbVotes, douban: row.douban)
        }
        if recent.count >= 60, let first = recent.min(by: { $0.value.1 < $1.value.1 }) { recent[first.key] = nil }
        recent[row.path] = (row, Date())
    }

    // Only visible cards wait for a slot. A click can take over an active request.
    func prepareVisible(_ item: ExploreTitle, client: CinemaClient?) async {
        guard client?.server.scheme == "https" else { return }
        while lookAhead.count >= 2 {
            guard selected == nil, lookAhead[item.path] == nil else { return }
            do { try await Task.sleep(for: .milliseconds(200)) } catch { return }
        }
        guard !Task.isCancelled else { return }
        await anticipate(item, client: client)
    }

    func anticipate(_ item: ExploreTitle, client: CinemaClient?) async {
        guard let client, client.server.scheme == "https", lookAhead.count < 2,
              lookAhead[item.path] == nil, selected == nil,
              Date().timeIntervalSince(recent[item.path]?.1 ?? .distantPast) > 180 else { return }
        let request = Task { try await client.get(item.path, as: ExploreTitle.self) }
        lookAhead[item.path] = request
        defer { lookAhead[item.path] = nil }
        if let row = try? await request.value, row.path == item.path, selected?.path != item.path {
            remember(row)
        }
    }

    func open(_ item: ExploreTitle, client: CinemaClient?, fresh: Bool = false) {
        guard let client else { return }
        let previous = fresh ? season : 0
        resetTitle()
        season = 0
        selected = rated(item)
        let token = generation
        if let (row, date) = recent[item.path] {
            details = row
            season = row.seasons?.first(where: { $0.number == previous })?.number ?? row.seasons?.first?.number ?? 0
            if !fresh && Date().timeIntervalSince(date) < 180 && row.blocked == nil { return }
        }
        loading = true
        if item.kind == .anime && details == nil {
            profileTask = Task { [weak self] in
                guard !Task.isCancelled else { return }
                guard let row = try? await client.get(item.path + "?profile=1", as: ExploreTitle.self),
                      row.path == item.path, let self, generation == token, details == nil, !Task.isCancelled else { return }
                details = row
            }
        }
        let preloaded = fresh ? nil : lookAhead[item.path]
        detailTask = Task { [weak self] in
            guard let self, !Task.isCancelled else { return }
            if self.recent[item.path] == nil,
               let (diskRow, diskDate) = await self.readDiskAsync("details", key: item.path, client: client, maxAge: 7 * 86400) as (ExploreTitle, Date)?,
               diskRow.path == item.path,
               self.generation == token, !Task.isCancelled {
                self.recent[item.path] = (diskRow, diskDate)
                if self.details == nil {
                    self.details = diskRow
                    self.season = diskRow.seasons?.first(where: { $0.number == previous })?.number ?? diskRow.seasons?.first?.number ?? 0
                }
                if !fresh && Date().timeIntervalSince(diskDate) < 180 && diskRow.blocked == nil {
                    self.loading = false
                    return
                }
            }
            do {
                let row: ExploreTitle
                if let preloaded {
                    row = try await preloaded.value
                } else {
                    row = try await client.get(item.path + (fresh ? "?refresh=1" : ""), as: ExploreTitle.self)
                }
                guard self.generation == token, !Task.isCancelled else { return }
                guard row.path == item.path else { throw CinemaFailure.decode("作品编号不一致") }
                details = row
                remember(row)
                if row.blocked == nil { writeDisk(row, bucket: "details", key: item.path, client: client) }
                season = row.seasons?.first(where: { $0.number == previous })?.number ?? row.seasons?.first?.number ?? 0
                loading = false
            } catch {
                guard self.generation == token, !Task.isCancelled else { return }
                self.error = error.localizedDescription
                loading = false
            }
        }
    }

    func syncJobs(_ jobs: [CinemaMediaJob]) {
        for (key, receipt) in receipts {
            guard let id = receipt.jobId, let job = jobs.first(where: { $0.id == id }) else { continue }
            if ["cancelled", "failed"].contains(job.status) {
                receipts[key] = ExploreReceipt(ok: false, status: job.status, message: job.message ?? "已停止")
            } else {
                receipts[key] = ExploreReceipt(ok: true, status: job.status, message: job.message ?? "后台处理中", jobId: id)
            }
        }
    }

    func key(_ item: ExploreTitle, _ number: Int) -> String {
        "\(item.targetKind ?? item.kind.rawValue)/\(item.tmdbId ?? item.id)/\(number)"
    }

    func clearUnconfirmedReceipt(for key: String) {
        if receipts[key]?.status == "unconfirmed" {
            receipts[key] = nil
        }
    }

    func perform(_ action: String, item: ExploreTitle, number: Int, store: CinemaStore) async {
        guard let client = store.client, store.me?.isOwner == true, store.discovery === self, item.blocked == nil,
              action == "follow" || action == "save",
              let tid = item.tmdbId, let kind = item.targetKind,
              (kind == "movie" && number == 0 && action == "save") ||
              (kind == "tv" && item.seasons?.contains(where: { $0.number == number && (action != "save" || $0.canSave) }) == true) else { return }
        let id = key(item, number)
        guard receipts[id]?.stop != true, pending.insert(id).inserted else { return }
        defer { pending.remove(id) }
        receipts[id] = nil
        do {
            let result = try await client.post(item.path, json: ["action": action, "season": number, "tmdb_id": tid,
                                                                "target_kind": kind], as: ExploreReceipt.self)
            guard store.discovery === self else { return }
            receipts[id] = result
            if result.jobId != nil {
                recent[item.path] = nil
                if store.activeSection == .ingest { await store.loadMediaJobs(silent: true) }
            }
            if result.ok && result.status == "following" {
                store.markFollowing(item.scheduleEntry)
            }
        } catch {
            guard store.discovery === self else { return }
            receipts[id] = ExploreReceipt(ok: false, status: "unconfirmed", message: "没有收到明确回执，请先核对入库任务或订阅。")
        }
        if selected?.path != item.path || number != season, let result = receipts[id] {
            store.showToast("《\(item.title)》\(result.message)", isError: !result.ok)
        }
    }
}

extension CinemaStore {
    func openExplore(_ text: String, kind: ExploreKind = .movie) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        discovery.explore.sortOrder = .hot
        discovery.explore.filter = ExploreFilter(kind: kind, query: trimmed)
        discovery.explore.draft = trimmed
        selectSection(.discover)
    }

    func openAnime(_ entry: CinemaScheduleItem) {
        guard let id = entry.bgmId else {
            openExplore(entry.name, kind: .anime)
            return
        }
        discovery.open(ExploreTitle(kind: .anime, id: id, title: entry.name, original: entry.nameJp,
                                    date: entry.airDate, score: entry.score, poster: entry.poster), client: client)
    }

    func markFollowing(_ entry: CinemaScheduleItem) {
        guard let client, let me else { return }
        guard var sc = schedule else {
            ensureScheduleLoaded(forceRefresh: true)
            return
        }
        func same(_ item: CinemaScheduleItem) -> Bool {
            if let id = entry.bgmId { return item.bgmId == id }
            return item.name == entry.name
        }
        for day in sc.days.indices {
            for i in sc.days[day].items.indices where same(sc.days[day].items[i]) {
                sc.days[day].items[i].subscribed = true
            }
        }
        if let i = sc.following.firstIndex(where: same) {
            sc.following[i].subscribed = true
        } else {
            var copy = entry
            copy.subscribed = true
            sc.following.insert(copy, at: 0)
        }
        schedule = sc
        if let date = scheduleLoadedAt {
            scheduleCache.save(sc, server: client.server.absoluteString, user: me, fetchedAt: date)
        }
    }
}

struct DoubanRating: Codable, Hashable {
    let imdbId: String?
    let score: Double?
    let votes: Int?
    let season: String?

    var label: String? {
        guard let score, score > 0, score <= 10, (votes ?? 0) > 0 else { return nil }
        let suffix = season.flatMap { $0.isEmpty ? nil : " " + $0 } ?? ""
        return String(format: "豆瓣 %.1f", score) + suffix
    }
}
