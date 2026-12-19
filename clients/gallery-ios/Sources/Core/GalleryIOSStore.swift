import Foundation
import Photos
import SwiftUI
import UIKit

enum GalleryIOSTab: String, CaseIterable, Identifiable {
    case mine = "我的"
    case pixiv = "Pixiv"
    case pinterest = "Pinterest"
    case manga = "漫画"

    var id: String { rawValue }

    var symbol: String {
        switch self {
        case .mine: return "photo.on.rectangle.angled"
        case .pixiv: return "sparkles"
        case .pinterest: return "square.grid.2x2"
        case .manga: return "book.pages"
        }
    }
}

@Observable
@MainActor
final class GalleryIOSStore {
    let client: GalleryIOSClient
    let imageLoader: GalleryIOSImageLoader

    var selectedTab: GalleryIOSTab = .mine
    var hideAI: Bool = false
    var showSensitive: Bool = false
    var toastMessage: String?

    // 我的图状态（支持全部混排、壁纸、画作、曲绘、搜索与随机逛逛）
    var mineCategory: String = "all" // all, walls, works, song_art
    var mineWallTheme: String = ""
    var mineQuery: String = ""
    var mineShuffleSeed: UInt32 = 0
    var wallThemes: [GalleryIOSWallTheme] = []
    private var rawWalls: [[String: Any]] = []
    private var wallGalleryURLs: [String: String] = [:]
    private var wallDirectURLs: [String: String] = [:]
    private var cachedWorks: [GalleryIOSItem] = []
    private var cachedFeaturedSongArt: [GalleryIOSItem] = []
    var mineItems: [GalleryIOSItem] = []

    // Pixiv 完整子榜与画师流状态
    static let pixivRankModes: [(id: String, label: String)] = [
        ("day", "日榜"),
        ("week", "周榜"),
        ("month", "月榜"),
        ("week_original", "原创"),
        ("rookie", "新人"),
        ("day_manga", "漫画"),
        ("day_male", "男性"),
        ("day_female", "女性"),
    ]
    static let pixivR18Modes: [(id: String, label: String)] = [
        ("recommended", "推荐"),
        ("day_r18", "日榜"),
        ("week_r18", "周榜"),
    ]

    var pixivFeed: String = "recommended" // recommended, follow, ranking, ugoira, manga, bookmarks, r18, search, author
    var pixivRankMode: String = "day"
    var pixivR18Mode: String = "recommended"
    var pixivQuery: String = ""
    var pixivAuthorID: String = ""
    var pixivAuthorInfo: GalleryIOSAuthorInfo?
    var pixivItems: [GalleryIOSItem] = []
    var pixivNext: String = ""
    var pixivSuggestions: [GalleryIOSTagItem] = []

    /// 严格对齐后端 gallery_sources.PIN_FEEDS = ("home", "board", "search")
    var pinterestFeed: String = "home"
    var pinterestBoardID: String = ""
    var pinterestBoards: [GalleryIOSPinterestBoard] = []
    var pinterestQuery: String = ""
    var pinterestItems: [GalleryIOSItem] = []
    var pinterestNext: String = ""

    /// 最近搜索历史（格式 "source:query"，同步箱庭 prefs + 本地兜底）
    private static let recentSearchesDefaultsKey = "galleryIOSRecentSearches"
    var recentSearches: [String] = []

    var mineLoading: Bool = false
    var pixivLoading: Bool = false
    var pinterestLoading: Bool = false
    var errorMessage: String?
    var needsAuth: Bool = false

    // 漫画状态
    var mangaShelf: [GalleryIOSMangaBook] = []
    var mangaDiscover: [GalleryIOSMangaBook] = []
    var mangaDiscoverLang: String = "copy"
    var mangaSearchQuery: String = ""
    var mangaLoading: Bool = false
    var mangaError: String?

    /// Google Photos 直链约 60 分钟过期，每 45 分钟自动刷新而非永久锁死
    static let directURLRefreshInterval: TimeInterval = 45 * 60
    private(set) var mineDirectFetchedAt: Date?
    private var mineGen = 0
    private var pixivGen = 0
    private var pinterestGen = 0
    private var toastTask: Task<Void, Never>?

    var isLoading: Bool {
        switch selectedTab {
        case .mine: return mineLoading
        case .pixiv: return pixivLoading
        case .pinterest: return pinterestLoading
        case .manga: return mangaLoading
        }
    }

    init(client: GalleryIOSClient? = nil) {
        let resolvedClient = client ?? GalleryIOSClient()
        self.client = resolvedClient
        self.imageLoader = GalleryIOSImageLoader(client: resolvedClient)
        if let bundled = GalleryIOSWallCatalog.loadBundled() {
            self.wallThemes = bundled.themes
            self.rawWalls = bundled.walls
        }
        self.recentSearches = UserDefaults.standard.stringArray(forKey: Self.recentSearchesDefaultsKey) ?? []
    }

    func bootstrap() async {
        _ = await client.restoreSession()
        await loadPrefs()
        await reloadCurrentTab()
    }

    func loadPrefs() async {
        guard let out = try? await client.json("/api/gallery/prefs"),
              let prefs = out["prefs"] as? [String: Any] else { return }
        hideAI = (prefs["hide_ai"] as? Bool) ?? false
        showSensitive = (prefs["show_sensitive"] as? Bool) ?? false
        if let remoteRecent = prefs["recent_searches"] as? [String], !remoteRecent.isEmpty {
            recentSearches = remoteRecent
            UserDefaults.standard.set(remoteRecent, forKey: Self.recentSearchesDefaultsKey)
        }
    }

    func savePrefs() async {
        _ = try? await client.json("/api/gallery/prefs", method: "POST", body: [
            "hide_ai": hideAI,
            "show_sensitive": showSensitive,
        ])
    }

    // MARK: - 最近搜索历史（支持按源读取、新增与单条删除）

    func recentQueries(for source: String) -> [String] {
        let prefix = source + ":"
        return recentSearches
            .filter { $0.hasPrefix(prefix) }
            .map { String($0.dropFirst(prefix.count)) }
            .reversed()
    }

    func recordSearch(source: String, query: String) {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return }
        let key = "\(source):\(q)"
        recentSearches = recentSearches.filter { $0 != key } + [key]
        if recentSearches.count > 40 {
            recentSearches = Array(recentSearches.suffix(40))
        }
        persistRecentSearches()
    }

    func deleteRecentSearch(source: String, query: String) {
        let key = "\(source):\(query)"
        recentSearches.removeAll { $0 == key }
        persistRecentSearches()
    }

    private func persistRecentSearches() {
        let snapshot = recentSearches
        UserDefaults.standard.set(snapshot, forKey: Self.recentSearchesDefaultsKey)
        Task {
            _ = try? await client.json("/api/gallery/prefs", method: "POST", body: ["recent_searches": snapshot])
        }
    }

    func showToast(_ message: String) {
        toastTask?.cancel()
        toastMessage = message
        toastTask = Task { @MainActor [weak self] in
            try? await Task.sleep(for: .seconds(2.2))
            guard !Task.isCancelled else { return }
            if self?.toastMessage == message {
                self?.toastMessage = nil
            }
        }
    }

    func reloadCurrentTab() async {
        switch selectedTab {
        case .mine: await loadMine(force: true)
        case .pixiv: await loadPixiv(reset: true)
        case .pinterest:
            await loadPinterestBoards()
            await loadPinterest(reset: true)
        case .manga: await loadMangaShelf()
        }
    }

    // MARK: - 我的图（支持全部混排、主题壁纸、画作、曲绘、搜索与随机逛逛）

    func shouldRefreshDirectURLs(now: Date = Date(), force: Bool = false) -> Bool {
        if force { return true }
        guard let fetchedAt = mineDirectFetchedAt else { return true }
        if wallGalleryURLs.isEmpty { return true }
        return now.timeIntervalSince(fetchedAt) >= Self.directURLRefreshInterval
    }

    static func seededShuffle(_ list: [GalleryIOSItem], seed: UInt32) -> [GalleryIOSItem] {
        var arr = list
        guard arr.count > 1, seed != 0 else { return arr }
        var s = seed
        for i in stride(from: arr.count - 1, through: 1, by: -1) {
            s &+= 0x6D2B79F5
            var t = (s ^ (s >> 15)) &* (1 | s)
            t = (t &+ ((t ^ (t >> 7)) &* (61 | t))) ^ t
            let r = Double(t ^ (t >> 14)) / 4294967296.0
            let j = Int(floor(r * Double(i + 1)))
            if i != j { arr.swapAt(i, j) }
        }
        return arr
    }

    func triggerMineShuffle() async {
        mineShuffleSeed = UInt32.random(in: 1...UInt32.max)
        if mineCategory != "all" { mineCategory = "all" }
        mineQuery = ""
        await loadMine()
    }

    func loadMine(force: Bool = false) async {
        mineGen += 1
        let g = mineGen
        mineLoading = true
        errorMessage = nil
        needsAuth = false
        defer { if g == mineGen { mineLoading = false } }

        do {
            if shouldRefreshDirectURLs(force: force) {
                if let out = try? await client.json("/api/gallery/media?kind=wall&limit=500&direct=1"),
                   let list = out["items"] as? [[String: Any]] {
                    guard g == mineGen else { return }
                    var urls: [String: String] = [:]
                    var directs: [String: String] = [:]
                    for it in list {
                        if let k = it["local_key"] as? String, !k.isEmpty,
                           let u = it["url"] as? String, !u.isEmpty {
                            urls[k] = u
                            if let d = it["direct_base_url"] as? String, !d.isEmpty {
                                directs[k] = d
                            }
                        }
                    }
                    wallGalleryURLs = urls
                    wallDirectURLs = directs
                    mineDirectFetchedAt = Date()
                }
            }

            let trimmedQuery = mineQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            if !trimmedQuery.isEmpty {
                let allWalls = rawWalls.compactMap { GalleryIOSItem(wall: $0, galleryURLs: wallGalleryURLs, directURLs: wallDirectURLs) }
                if cachedWorks.isEmpty || force {
                    if let out = try? await client.json("/api/atelier/results?scope=works&limit=200&direct=1"),
                       let list = out["images"] as? [[String: Any]] {
                        cachedWorks = list.compactMap(GalleryIOSItem.init(atelier:))
                    }
                }
                var songHits: [GalleryIOSItem] = []
                if let out = try? await client.json("/api/atelier/results?" + GalleryIOSClient.queryString([
                    ("scope", "song_art"),
                    ("q", trimmedQuery),
                    ("limit", "120"),
                    ("direct", "1"),
                ])),
                   let list = out["images"] as? [[String: Any]] {
                    songHits = list.compactMap(GalleryIOSItem.init(atelier:))
                }
                guard g == mineGen else { return }
                let workHits = cachedWorks.filter { $0.searchBlob.contains(trimmedQuery) || $0.title.lowercased().contains(trimmedQuery) }
                let wallHits = allWalls.filter { $0.searchBlob.contains(trimmedQuery) || $0.title.lowercased().contains(trimmedQuery) }
                var seenIDs = Set<String>()
                mineItems = (workHits + wallHits + songHits).filter { seenIDs.insert($0.id).inserted }
                return
            }

            switch mineCategory {
            case "works":
                let out = try await client.json("/api/atelier/results?scope=works&limit=200&direct=1")
                guard g == mineGen else { return }
                let list = (out["images"] as? [[String: Any]]) ?? []
                let parsed = list.compactMap(GalleryIOSItem.init(atelier:))
                cachedWorks = parsed
                mineItems = parsed
            case "song_art":
                let out = try await client.json("/api/atelier/results?scope=song_art&limit=120&direct=1")
                guard g == mineGen else { return }
                let list = (out["images"] as? [[String: Any]]) ?? []
                mineItems = list.compactMap(GalleryIOSItem.init(atelier:))
            case "walls":
                let allWalls = rawWalls.compactMap { GalleryIOSItem(wall: $0, galleryURLs: wallGalleryURLs, directURLs: wallDirectURLs) }
                if mineWallTheme.isEmpty {
                    mineItems = allWalls
                } else {
                    mineItems = allWalls.filter { $0.themeID == mineWallTheme }
                }
            default:
                // "all": 壁纸 + 画作 + 精选曲绘混排，支持随机逛逛
                let allWalls = rawWalls.compactMap { GalleryIOSItem(wall: $0, galleryURLs: wallGalleryURLs, directURLs: wallDirectURLs) }
                if cachedWorks.isEmpty || force {
                    if let out = try? await client.json("/api/atelier/results?scope=works&limit=200&direct=1"),
                       let list = out["images"] as? [[String: Any]] {
                        cachedWorks = list.compactMap(GalleryIOSItem.init(atelier:))
                    }
                }
                if cachedFeaturedSongArt.isEmpty || force {
                    if let out = try? await client.json("/api/atelier/results?scope=song_art&featured=1&limit=100&direct=1"),
                       let list = out["images"] as? [[String: Any]] {
                        cachedFeaturedSongArt = list.compactMap(GalleryIOSItem.init(atelier:))
                    }
                }
                guard g == mineGen else { return }
                let wList = mineShuffleSeed != 0 ? Self.seededShuffle(allWalls, seed: mineShuffleSeed) : allWalls
                let kList = mineShuffleSeed != 0 ? Self.seededShuffle(cachedWorks, seed: mineShuffleSeed ^ 0x51A7) : cachedWorks
                let sList = mineShuffleSeed != 0 ? Self.seededShuffle(cachedFeaturedSongArt, seed: mineShuffleSeed ^ 0x9E37) : cachedFeaturedSongArt
                var merged: [GalleryIOSItem] = []
                merged.reserveCapacity(wList.count + kList.count + sList.count)
                var wi = 0, ki = 0, si = 0
                if mineShuffleSeed == 0 {
                    while ki < kList.count && ki < 4 { merged.append(kList[ki]); ki += 1 }
                }
                while wi < wList.count || ki < kList.count || si < sList.count {
                    for _ in 0..<3 where wi < wList.count { merged.append(wList[wi]); wi += 1 }
                    if si < sList.count { merged.append(sList[si]); si += 1 }
                    if ki < kList.count { merged.append(kList[ki]); ki += 1 }
                    if wi >= wList.count && ki >= kList.count {
                        while si < sList.count { merged.append(sList[si]); si += 1 }
                    }
                }
                var seenIDs = Set<String>()
                mineItems = merged.filter { seenIDs.insert($0.id).inserted }
            }
        } catch let err as GalleryIOSError {
            guard g == mineGen else { return }
            errorMessage = err.message
            needsAuth = (err.status == 401)
        } catch {
            guard g == mineGen else { return }
            if (error as? URLError)?.code == .cancelled || error is CancellationError { return }
            errorMessage = "加载失败，请稍后重试"
        }
    }

    func deleteMineItems(_ targets: [GalleryIOSItem]) async {
        let deletable = targets.filter { !$0.isRemote && ["wall", "atelier"].contains($0.mineKind) }
        guard !deletable.isEmpty else { return }
        var removedIDs = Set<String>()
        for it in deletable {
            if it.mineKind == "wall", !it.localKey.isEmpty {
                if (try? await client.json("/api/gallery/trash", method: "POST", body: ["kind": "wall", "key": it.localKey])) != nil {
                    removedIDs.insert(it.id)
                }
            } else if it.mineKind == "atelier", let aid = it.atelierImageID {
                if (try? await client.json("/api/atelier/images/\(aid)/delete", method: "POST", body: [:])) != nil {
                    removedIDs.insert(it.id)
                    cachedWorks.removeAll { $0.id == it.id }
                    cachedFeaturedSongArt.removeAll { $0.id == it.id }
                }
            }
        }
        if !removedIDs.isEmpty {
            mineItems.removeAll { removedIDs.contains($0.id) }
            showToast("已删除 \(removedIDs.count) 张图片")
        } else {
            showToast("删除失败，请稍后重试")
        }
    }

    func importImageToAtelier(data: Data) async -> Bool {
        guard !data.isEmpty else { return false }
        guard let targetURL = client.url(for: "/api/atelier/import") else { return false }
        showToast("正在上传到画作…")
        var req = URLRequest(url: targetURL)
        req.httpMethod = "POST"
        req.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        req.httpBody = data
        client.decorateRequest(&req)
        do {
            let (respData, resp) = try await client.session.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if (200..<300).contains(code) {
                showToast("已导入到画作")
                if mineCategory == "works" || mineCategory == "all" {
                    await loadMine(force: true)
                }
                return true
            }
            let parsed = (try? JSONSerialization.jsonObject(with: respData)) as? [String: Any]
            let detail = (parsed?["detail"] as? String) ?? "导入失败（\(code)）"
            showToast(detail)
            return false
        } catch {
            showToast("上传失败，请稍后重试")
            return false
        }
    }

    // MARK: - Pixiv（完整子榜、画师流、相似作品与关注）

    func openPixivAuthor(id: String, name: String, avatar: String = "", followed: Bool = false) async {
        guard !id.isEmpty else { return }
        selectedTab = .pixiv
        pixivFeed = "author"
        pixivAuthorID = id
        pixivAuthorInfo = GalleryIOSAuthorInfo(id: id, name: name, avatar: avatar, followed: followed)
        async let infoTask: GalleryIOSAuthorInfo? = fetchAuthorInfo(authorID: id)
        await loadPixiv(reset: true)
        if let fresh = await infoTask, pixivAuthorID == id {
            pixivAuthorInfo = fresh
        }
    }

    func loadPixiv(reset: Bool) async {
        if !reset && (pixivNext.isEmpty || pixivLoading) { return }
        if reset { pixivGen += 1 }
        let g = pixivGen
        pixivLoading = true
        errorMessage = nil
        needsAuth = false
        defer { if g == pixivGen { pixivLoading = false } }

        var params: [(String, String)] = [
            ("source", "pixiv"),
            ("feed", pixivFeed),
        ]
        if pixivFeed == "ranking" {
            params.append(("mode", pixivRankMode))
        } else if pixivFeed == "r18" {
            params.append(("mode", pixivR18Mode))
        } else if pixivFeed == "author" {
            guard !pixivAuthorID.isEmpty else {
                pixivItems = []
                pixivNext = ""
                return
            }
            params.append(("author_id", pixivAuthorID))
            params.append(("mode", "all"))
        } else if pixivFeed == "search" {
            let trimmed = pixivQuery.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else {
                pixivItems = []
                pixivNext = ""
                return
            }
            params.append(("q", trimmed))
        }
        if !reset && !pixivNext.isEmpty {
            params.append(("next", pixivNext))
        }
        if hideAI { params.append(("no_ai", "1")) }

        let inR18 = (pixivFeed == "r18")
        do {
            let out = try await client.json("/api/gallery/feed?" + GalleryIOSClient.queryString(params))
            guard g == pixivGen else { return }
            let raw = (out["items"] as? [[String: Any]]) ?? []
            var parsed = raw.compactMap(GalleryIOSItem.init(remote:))
            if hideAI { parsed = parsed.filter { !$0.isAI } }
            if !showSensitive && !inR18 { parsed = parsed.filter { !$0.isSensitive } }
            if reset {
                pixivItems = parsed
            } else {
                let seen = Set(pixivItems.map(\.id))
                pixivItems.append(contentsOf: parsed.filter { !seen.contains($0.id) })
            }
            pixivNext = (out["next"] as? String) ?? ""
        } catch let err as GalleryIOSError {
            guard g == pixivGen else { return }
            errorMessage = err.message
            needsAuth = (err.status == 401)
        } catch {
            guard g == pixivGen else { return }
            if (error as? URLError)?.code == .cancelled || error is CancellationError { return }
            errorMessage = "加载 Pixiv 失败"
        }
    }

    func fetchPixivSuggestions(for query: String) async {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { pixivSuggestions = []; return }
        let path = "/api/gallery/feed?" + GalleryIOSClient.queryString([("source", "pixiv"), ("feed", "suggest"), ("q", q)])
        guard let out = try? await client.json(path), !Task.isCancelled else { return }
        if let raw = out["tags"] as? [[String: Any]] {
            pixivSuggestions = raw.compactMap { d in
                guard let name = d["name"] as? String, !name.isEmpty else { return nil }
                return GalleryIOSTagItem(name: name, translated: (d["translated"] as? String) ?? "")
            }
        }
    }

    func fetchAuthorInfo(authorID: String) async -> GalleryIOSAuthorInfo? {
        guard !authorID.isEmpty else { return nil }
        let path = "/api/gallery/author?" + GalleryIOSClient.queryString([("id", authorID)])
        guard let out = try? await client.json(path),
              let raw = out["author"] as? [String: Any] else { return nil }
        return GalleryIOSAuthorInfo(dict: raw)
    }

    func toggleFollowAuthor(authorID: String, name: String, currentlyFollowed: Bool) async -> Bool {
        guard !authorID.isEmpty else { return currentlyFollowed }
        let target = !currentlyFollowed
        do {
            let out = try await client.json("/api/gallery/follow", method: "POST", body: [
                "source": "pixiv",
                "author_id": authorID,
                "follow": target,
            ])
            let nowFollowed = (out["followed"] as? Bool) ?? target
            if pixivAuthorInfo?.id == authorID {
                pixivAuthorInfo?.followed = nowFollowed
            }
            for i in pixivItems.indices where pixivItems[i].authorID == authorID {
                pixivItems[i].authorFollowed = nowFollowed
            }
            let who = name.isEmpty ? "画师" : "「\(name)」"
            showToast(nowFollowed ? "已关注\(who)" : "已取消关注\(who)")
            return nowFollowed
        } catch let err as GalleryIOSError {
            showToast(err.message)
            return currentlyFollowed
        } catch {
            showToast("关注状态修改失败")
            return currentlyFollowed
        }
    }

    func fetchRelatedItems(source: String, rawID: String, next: String = "") async -> (items: [GalleryIOSItem], next: String) {
        var params: [(String, String)] = [
            ("source", source),
            ("feed", "related"),
            ("id", rawID),
        ]
        if !next.isEmpty { params.append(("next", next)) }
        guard let out = try? await client.json("/api/gallery/feed?" + GalleryIOSClient.queryString(params)) else {
            return ([], "")
        }
        let raw = (out["items"] as? [[String: Any]]) ?? []
        var parsed = raw.compactMap(GalleryIOSItem.init(remote:))
        if hideAI { parsed = parsed.filter { !$0.isAI } }
        if !showSensitive { parsed = parsed.filter { !$0.isSensitive } }
        return (parsed, (out["next"] as? String) ?? "")
    }

    // MARK: - Pinterest

    func loadPinterestBoards() async {
        guard let out = try? await client.json("/api/gallery/feed?source=pinterest&feed=boards"),
              let raw = out["boards"] as? [[String: Any]] else { return }
        pinterestBoards = raw.compactMap { b in
            guard let id = b["id"] as? String, !id.isEmpty,
                  let name = b["name"] as? String, !name.isEmpty else { return nil }
            let count = (b["count"] as? NSNumber)?.intValue ?? 0
            return GalleryIOSPinterestBoard(id: id, name: name, count: count)
        }
    }

    func loadPinterest(reset: Bool) async {
        if !reset && (pinterestNext.isEmpty || pinterestLoading) { return }
        if reset { pinterestGen += 1 }
        let g = pinterestGen
        pinterestLoading = true
        errorMessage = nil
        needsAuth = false
        defer { if g == pinterestGen { pinterestLoading = false } }

        // 兜底校验：后端仅支持 home / board / search，拒绝历史残留非法 feed
        let safeFeed: String
        switch pinterestFeed {
        case "board": safeFeed = pinterestBoardID.isEmpty ? "home" : "board"
        case "search": safeFeed = "search"
        default: safeFeed = "home"
        }
        if safeFeed != pinterestFeed { pinterestFeed = safeFeed }

        var params: [(String, String)] = [
            ("source", "pinterest"),
            ("feed", safeFeed),
        ]
        if safeFeed == "board" {
            params.append(("board", pinterestBoardID))
        }
        if safeFeed == "search" {
            let trimmed = pinterestQuery.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmed.isEmpty else {
                pinterestItems = []
                pinterestNext = ""
                return
            }
            params.append(("q", trimmed))
        }
        if !reset && !pinterestNext.isEmpty {
            params.append(("next", pinterestNext))
        }

        do {
            let out = try await client.json("/api/gallery/feed?" + GalleryIOSClient.queryString(params))
            guard g == pinterestGen else { return }
            let raw = (out["items"] as? [[String: Any]]) ?? []
            let parsed = raw.compactMap(GalleryIOSItem.init(remote:))
            if reset {
                pinterestItems = parsed
            } else {
                let seen = Set(pinterestItems.map(\.id))
                pinterestItems.append(contentsOf: parsed.filter { !seen.contains($0.id) })
            }
            pinterestNext = (out["next"] as? String) ?? ""
        } catch let err as GalleryIOSError {
            guard g == pinterestGen else { return }
            errorMessage = err.message
            needsAuth = (err.status == 401)
        } catch {
            guard g == pinterestGen else { return }
            if (error as? URLError)?.code == .cancelled || error is CancellationError { return }
            errorMessage = "加载 Pinterest 失败"
        }
    }

    // MARK: - 收藏、拷贝、分享与保存相册

    func toggleFavorite(_ item: GalleryIOSItem) async -> Bool {
        guard item.isRemote else { return false }
        if item.source == "pinterest" && item.isFaved {
            showToast("拼趣暂不支持取消收藏")
            return true
        }
        let targetFav = (item.source == "pixiv") ? !item.isFaved : true
        do {
            let out = try await client.json("/api/gallery/fav", method: "POST", body: [
                "source": item.source,
                "id": item.rawID,
                "fav": targetFav,
            ])
            let newState = (out["faved"] as? Bool) ?? targetFav
            updateFavState(id: item.id, faved: newState)
            if newState {
                UIImpactFeedbackGenerator(style: .light).impactOccurred()
                showToast(item.source == "pinterest" ? "已存进拼趣画板" : "已收藏")
            } else {
                showToast("已取消收藏")
            }
            return newState
        } catch let err as GalleryIOSError {
            showToast(err.message)
            return item.isFaved
        } catch {
            showToast("操作失败")
            return item.isFaved
        }
    }

    func batchFavorite(items: [GalleryIOSItem]) async {
        let targets = items.filter { $0.isRemote && !$0.isFaved }
        guard !targets.isEmpty else {
            showToast("所选作品均已收藏")
            return
        }
        showToast("正在收藏 \(targets.count) 件作品…")
        var okCount = 0
        for item in targets {
            do {
                let out = try await client.json("/api/gallery/fav", method: "POST", body: [
                    "source": item.source,
                    "id": item.rawID,
                    "fav": true,
                ])
                let faved = (out["faved"] as? Bool) ?? true
                updateFavState(id: item.id, faved: faved)
                if faved { okCount += 1 }
            } catch {
                continue
            }
        }
        showToast(okCount == targets.count ? "已收藏 \(okCount) 件作品" : "已收藏 \(okCount)/\(targets.count) 件作品")
    }

    private func updateFavState(id: String, faved: Bool) {
        if let idx = pixivItems.firstIndex(where: { $0.id == id }) {
            pixivItems[idx].isFaved = faved
        }
        if let idx = pinterestItems.firstIndex(where: { $0.id == id }) {
            pinterestItems[idx].isFaved = faved
        }
    }

    func fetchOriginalImage(item: GalleryIOSItem, page: Int, fallbackImage: UIImage? = nil) async -> UIImage? {
        let fullPath = item.fullURL(page: page)
        let fb = page == 0 ? item.fullFallback : ""
        let cid = item.cacheID("f", page: page)
        if let data = await imageLoader.fetchRawData(rawPath: fullPath, fallbackPath: fb, cacheID: cid),
           let img = UIImage(data: data) {
            return img
        }
        if let fallbackImage { return fallbackImage }
        return await imageLoader.loadImage(
            rawPath: item.regularURL(page: page),
            fallbackPath: page == 0 ? item.regularFallback : "",
            cacheID: item.cacheID("r", page: page),
            maxPixel: 2400
        )
    }

    func copyImage(item: GalleryIOSItem, page: Int, loadedImage: UIImage? = nil) async {
        showToast("正在拷贝原图…")
        guard let image = await fetchOriginalImage(item: item, page: page, fallbackImage: loadedImage) else {
            showToast("原图拉取失败")
            return
        }
        UIPasteboard.general.image = image
        UIImpactFeedbackGenerator(style: .light).impactOccurred()
        showToast("已拷贝原图")
    }

    func saveToPhotos(item: GalleryIOSItem, page: Int) async -> Bool {
        showToast("正在保存原图…")
        let fullPath = item.fullURL(page: page)
        let fb = page == 0 ? item.fullFallback : ""
        let cid = item.cacheID("f", page: page)
        guard let data = await imageLoader.fetchRawData(rawPath: fullPath, fallbackPath: fb, cacheID: cid) else {
            showToast("原图拉取失败")
            return false
        }
        let status = await PHPhotoLibrary.requestAuthorization(for: .addOnly)
        guard status == .authorized || status == .limited else {
            showToast("请在系统设置中允许访问相册")
            return false
        }
        do {
            try await PHPhotoLibrary.shared().performChanges {
                let req = PHAssetCreationRequest.forAsset()
                req.addResource(with: .photo, data: data, options: nil)
            }
            UINotificationFeedbackGenerator().notificationOccurred(.success)
            if item.mineKind == "wall" {
                showToast("已存相册 · 可在系统设置中设为壁纸")
            } else {
                showToast("已保存到系统相册")
            }
            return true
        } catch {
            showToast("保存失败：\(error.localizedDescription)")
            return false
        }
    }

    func saveMultipleToPhotos(items: [GalleryIOSItem]) async {
        guard !items.isEmpty else { return }
        let status = await PHPhotoLibrary.requestAuthorization(for: .addOnly)
        guard status == .authorized || status == .limited else {
            showToast("请在系统设置中允许访问相册")
            return
        }
        showToast("正在保存 \(items.count) 张图片…")
        var saved = 0
        for item in items {
            let fullPath = item.fullURL(page: 0)
            guard let data = await imageLoader.fetchRawData(
                rawPath: fullPath,
                fallbackPath: item.fullFallback,
                cacheID: item.cacheID("f", page: 0)
            ) else { continue }
            do {
                try await PHPhotoLibrary.shared().performChanges {
                    let req = PHAssetCreationRequest.forAsset()
                    req.addResource(with: .photo, data: data, options: nil)
                }
                saved += 1
            } catch {
                continue
            }
        }
        if saved > 0 { UINotificationFeedbackGenerator().notificationOccurred(.success) }
        showToast(saved == items.count ? "已保存 \(saved) 张到相册" : "已保存 \(saved)/\(items.count) 张到相册")
    }

    // MARK: - 漫画（严格对齐 hakoniwa/books_manga.py 路由与字段）

    nonisolated static func mangaCatalogPath(lang: String = "copy", page: Int = 1, query: String) -> String {
        let safeLang = ["copy", "zh", "ja"].contains(lang) ? lang : "copy"
        let encoded = GalleryIOSClient.encodeQueryComponent(query)
        return "/api/books/manga/catalog/\(safeLang)/\(max(1, page))?q=\(encoded)"
    }

    nonisolated static func mangaPageCountPath(bookID: Int, chapterID: Int) -> String {
        "/api/books/manga/\(bookID)/\(chapterID)"
    }

    nonisolated static func mangaShelfSavePath(bookID: Int) -> String {
        "/api/books/manga/shelf/\(bookID)"
    }

    func loadMangaShelf() async {
        mangaLoading = true
        mangaError = nil
        defer { mangaLoading = false }
        do {
            guard let u = client.url(for: "/api/books/manga/shelf") else { return }
            var req = URLRequest(url: u)
            client.decorateRequest(&req)
            let (data, resp) = try await client.session.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if code == 401 {
                client.markSessionExpired()
                needsAuth = true
                mangaError = "请先登录箱庭以查看漫画书架"
                return
            }
            guard (200..<300).contains(code) else {
                mangaError = "书架加载失败（\(code)）"
                return
            }
            struct ShelfResp: Decodable { let items: [GalleryIOSMangaBook] }
            let decoded = try JSONDecoder().decode(ShelfResp.self, from: data)
            mangaShelf = decoded.items
        } catch {
            mangaError = "书架加载失败"
        }
    }

    func searchManga(query: String, lang: String? = nil) async {
        let targetLang = lang ?? mangaDiscoverLang
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        mangaLoading = true
        mangaError = nil
        defer { mangaLoading = false }
        let path = Self.mangaCatalogPath(lang: targetLang, page: 1, query: q)
        guard let u = client.url(for: path) else { return }
        var req = URLRequest(url: u)
        client.decorateRequest(&req)
        do {
            let (data, resp) = try await client.session.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if code == 401 {
                client.markSessionExpired()
                needsAuth = true
                mangaError = "请先登录箱庭"
                return
            }
            guard (200..<300).contains(code) else {
                mangaError = "加载失败（\(code)）"
                return
            }
            struct CatalogItem: Decodable { let id: Int; let title: String }
            struct CatalogResp: Decodable { let items: [CatalogItem] }
            let decoded = try JSONDecoder().decode(CatalogResp.self, from: data)
            let shelfByID = Dictionary(uniqueKeysWithValues: mangaShelf.map { ($0.id, $0) })
            mangaDiscover = decoded.items.map { shelfByID[$0.id] ?? GalleryIOSMangaBook(id: $0.id, title: $0.title, lang: targetLang) }
        } catch {
            mangaError = "漫画图源加载失败"
        }
    }

    func fetchMangaInfo(bookID: Int) async -> GalleryIOSMangaBookInfo? {
        guard let out = try? await client.json("/api/books/manga/\(bookID)/info") else { return nil }
        let raw = (out["info"] as? [String: Any]) ?? out
        return GalleryIOSMangaBookInfo(dict: raw)
    }

    func fetchMangaChapters(bookID: Int) async throws -> [GalleryIOSMangaChapter] {
        guard let u = client.url(for: "/api/books/manga/\(bookID)/chapters") else { return [] }
        var req = URLRequest(url: u)
        client.decorateRequest(&req)
        let (data, resp) = try await client.session.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else {
            throw GalleryIOSError(message: "章节拉取失败（\(code)）", status: code)
        }
        struct ChResp: Decodable {
            let items: [GalleryIOSMangaChapter]?
            let chapters: [GalleryIOSMangaChapter]?
        }
        let decoded = try JSONDecoder().decode(ChResp.self, from: data)
        return decoded.items ?? decoded.chapters ?? []
    }

    func fetchMangaPageCount(bookID: Int, chapterID: Int) async throws -> Int {
        let out = try await client.json(Self.mangaPageCountPath(bookID: bookID, chapterID: chapterID))
        return (out["count"] as? NSNumber)?.intValue ?? 0
    }

    func toggleMangaPin(book: GalleryIOSMangaBook) async -> Bool {
        let nextPinned = !book.pinned
        let safeLang = ["copy", "zh", "ja"].contains(book.lang) ? book.lang : "copy"
        do {
            _ = try await client.json(Self.mangaShelfSavePath(bookID: book.id), method: "POST", body: [
                "lang": safeLang,
                "title": book.title,
                "action": nextPinned ? "pin" : "unpin",
                "pinned": nextPinned,
            ])
            if let idx = mangaShelf.firstIndex(where: { $0.id == book.id }) {
                mangaShelf[idx].pinned = nextPinned
            } else if nextPinned {
                var added = book
                added.pinned = true
                mangaShelf.insert(added, at: 0)
            }
            if let idx = mangaDiscover.firstIndex(where: { $0.id == book.id }) {
                mangaDiscover[idx].pinned = nextPinned
            }
            showToast(nextPinned ? "已收藏到漫画书架" : "已取消收藏")
            return nextPinned
        } catch {
            showToast("操作失败")
            return book.pinned
        }
    }

    func saveMangaProgress(book: GalleryIOSMangaBook, chapter: GalleryIOSMangaChapter, page: Int, count: Int) async {
        guard count > 0 else { return }
        let safePage = max(0, min(page, count - 1))
        let safeLang = ["copy", "zh", "ja"].contains(book.lang) ? book.lang : "copy"
        let progress = GalleryIOSMangaProgress(chapter: chapter, page: safePage, count: count, at: Int64(Date().timeIntervalSince1970 * 1000))
        if let idx = mangaShelf.firstIndex(where: { $0.id == book.id }) {
            mangaShelf[idx].progress = progress
        }
        _ = try? await client.json(Self.mangaShelfSavePath(bookID: book.id), method: "POST", body: [
            "lang": safeLang,
            "title": book.title,
            "action": "read",
            "chapter": ["id": chapter.id, "title": chapter.title],
            "page": safePage,
            "count": count,
            "at": progress.at ?? Int64(Date().timeIntervalSince1970 * 1000),
        ])
    }
}
