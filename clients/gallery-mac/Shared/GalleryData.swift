import AppKit
import ImageIO
import SDWebImage

// 原生看图（共享核心）的数据层：条目、偏好、接口、图片加载。
// 2026-11-18 用户问「做成真正的 app 而不是套壳浏览器会不会更好」，随后说「做一版看看」：先只把看图做成原生的，给他对比手感。
// 2026-12-14 拆出为独立 macOS「看图」与旧箱庭 Mac 壳共享的数据层：旧壳通过扩展同步 WKWebView cookie，独立端通过 GalleryAuthSessionProvider 注入会话。

let galleryBase = URL(string: "https://hakoniwa.example.com")!

struct GalleryTagItem: Equatable {
    var name: String
    var translated: String

    var displayText: String {
        let t = translated.trimmingCharacters(in: .whitespacesAndNewlines)
        if t.isEmpty || t.caseInsensitiveCompare(name) == .orderedSame { return name }
        return "\(name) · \(t)"
    }
}

struct GalleryAuthorInfo: Equatable {
    var id: String
    var name: String
    var avatar: String
    var followed: Bool
    var comment: String
    var totalIllusts: Int
    var totalManga: Int

    init(id: String, name: String, avatar: String = "", followed: Bool = false, comment: String = "", totalIllusts: Int = 0, totalManga: Int = 0) {
        self.id = id
        self.name = name
        self.avatar = avatar
        self.followed = followed
        self.comment = comment
        self.totalIllusts = totalIllusts
        self.totalManga = totalManga
    }

    init?(dict d: [String: Any]) {
        guard let id = d["id"] as? String, !id.isEmpty else { return nil }
        self.id = id
        name = d["name"] as? String ?? ""
        avatar = d["avatar"] as? String ?? ""
        followed = d["followed"] as? Bool ?? false
        comment = d["comment"] as? String ?? ""
        totalIllusts = (d["total_illusts"] as? NSNumber)?.intValue ?? 0
        totalManga = (d["total_manga"] as? NSNumber)?.intValue ?? 0
    }
}

struct GalleryItem {
    var source: String          // pixiv / pinterest / mine
    var id: String
    var thumb: String
    var regular: String         // 看大图默认用的那档（pixiv 长边 1200）
    var full: String            // 原图
    var w: CGFloat
    var h: CGFloat
    var title: String
    var author: String
    var authorID: String
    var authorAvatar = ""
    var authorFollowed = false
    var caption = ""
    var createDate = ""
    var pages: Int
    var faved: Bool
    var link: String
    var ai: Bool
    var sensitive: Bool
    var type: String
    var tags: [String]
    var tagItems: [GalleryTagItem] = []
    var pageThumb: [String]
    var pageReg: [String]
    var pageFull: [String]
    var mineKind = ""           // 我的图：wall / draw / atelier（回收站按「种类:键」认）
    var localKey = ""
    var localSrc = ""           // 我的图：站内的原始地址（设成壁纸用它）
    var ugoira: String          // pixiv 动图：服务器合成好的动态 WebP 的地址，没有就是空
    var isSongArt = false
    var themeID = ""
    var themeLabel = ""
    var searchBlob = ""
    var atelierImageID: Int?
    var loc = ""
    /// 瀑布流网格里可选的视觉裁切高宽比（不影响全屏大图与原图真实尺寸）
    var tileAspectOverride: CGFloat?
    /// 直连谷歌图床失败或过期时自动回退到箱庭 OCI 的兜底地址，以及跨 60 分钟直链轮换的稳定缓存键
    var thumbFallback = ""
    var regularFallback = ""
    var fullFallback = ""
    var stableKey = ""

    var isRemote: Bool { source != "mine" && source != "local" && source != "manga" }
    var key: String { source + ":" + id }
    /// 是否是动图（Pixiv ugoira、本地/远程 GIF 或动态 WebP）
    var isGIF: Bool {
        for raw in [localSrc, full, regular, thumb] where !raw.isEmpty {
            let clean = raw.components(separatedBy: "?").first ?? raw
            if clean.lowercased().hasSuffix(".gif") { return true }
        }
        return false
    }
    var isAnimatedMedia: Bool { !ugoira.isEmpty || type == "ugoira" || isGIF }
    var effectiveTagItems: [GalleryTagItem] {
        if !tagItems.isEmpty { return tagItems }
        return tags.map { GalleryTagItem(name: $0, translated: "") }
    }
    func cacheID(_ role: String) -> String { stableKey.isEmpty ? "" : "\(stableKey):\(role)" }
    var mineSourceLabel: String {
        if mineKind == "local" { return "本机图片" }
        if mineKind == "wall" { return themeLabel.isEmpty ? "壁纸" : "壁纸 · \(themeLabel)" }
        if mineKind == "atelier" { return isSongArt ? "曲绘" : "画作" }
        if mineKind == "draw" { return "画作" }
        return "我的图"
    }
    /// 高 / 宽。瀑布流里太扁太长的收一收，免得一张图占掉整列。
    var aspect: CGFloat {
        if let o = tileAspectOverride { return o }
        guard w > 0, h > 0 else { return 1.3 }
        return min(2.6, max(0.42, h / w))
    }
    var pageCount: Int { max(1, pageReg.isEmpty ? 1 : pageReg.count) }

    func thumbURL(page: Int) -> String {
        page < pageThumb.count && !pageThumb[page].isEmpty ? pageThumb[page] : thumb
    }
    func regularURL(page: Int) -> String {
        if page < pageReg.count, !pageReg[page].isEmpty { return pageReg[page] }
        if page == 0, !regular.isEmpty { return regular }
        return fullURL(page: page)
    }
    func fullURL(page: Int) -> String {
        if page < pageFull.count, !pageFull[page].isEmpty { return pageFull[page] }
        return full.isEmpty ? thumb : full
    }

    init?(remote d: [String: Any]) {
        guard let id = d["id"] as? String, !id.isEmpty, let src = d["src"] as? String, !src.isEmpty else { return nil }
        source = d["source"] as? String ?? "pixiv"
        self.id = id
        thumb = src
        regular = d["regular"] as? String ?? ""
        full = d["full"] as? String ?? ""
        w = CGFloat((d["w"] as? NSNumber)?.doubleValue ?? 0)
        h = CGFloat((d["h"] as? NSNumber)?.doubleValue ?? 0)
        title = d["name"] as? String ?? ""
        author = d["author"] as? String ?? ""
        authorID = d["author_id"] as? String ?? ""
        authorAvatar = d["author_avatar"] as? String ?? ""
        authorFollowed = d["author_followed"] as? Bool ?? false
        caption = d["caption"] as? String ?? ""
        createDate = d["create_date"] as? String ?? ""
        pages = (d["pages"] as? NSNumber)?.intValue ?? 1
        faved = d["faved"] as? Bool ?? false
        link = d["link"] as? String ?? ""
        ai = d["ai"] as? Bool ?? false
        sensitive = d["sensitive"] as? Bool ?? false
        type = d["type"] as? String ?? ""
        tags = d["tags"] as? [String] ?? []
        if let rawItems = d["tag_items"] as? [[String: Any]] {
            var parsed: [GalleryTagItem] = []
            var seenNames = Set<String>()
            for t in rawItems {
                guard let name = (t["name"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines),
                      !name.isEmpty, seenNames.insert(name).inserted else { continue }
                let translated = (t["translated"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                parsed.append(GalleryTagItem(name: name, translated: translated))
            }
            tagItems = parsed
        } else {
            tagItems = tags.map { GalleryTagItem(name: $0, translated: "") }
        }
        pageThumb = d["page_src"] as? [String] ?? []
        pageReg = d["page_reg"] as? [String] ?? []
        pageFull = d["page_full"] as? [String] ?? []
        ugoira = d["ugoira"] as? String ?? ""
        // Pinterest CDN 直连不稳定时自动生成箱庭代理兜底地址
        if let fb = GalleryAPI.shared.proxyFallbackURL(for: thumb)?.absoluteString {
            thumbFallback = fb
        }
        if !regular.isEmpty, let fb = GalleryAPI.shared.proxyFallbackURL(for: regular)?.absoluteString {
            regularFallback = fb
        } else if !thumbFallback.isEmpty, regular.isEmpty {
            regularFallback = thumbFallback
        }
        if !full.isEmpty, let fb = GalleryAPI.shared.proxyFallbackURL(for: full)?.absoluteString {
            fullFallback = fb
        }
    }

    init?(mine d: [String: Any]) {
        guard let n = (d["id"] as? NSNumber)?.intValue, let url = d["url"] as? String, !url.isEmpty else { return nil }
        source = "mine"
        id = String(n)
        // 迁到谷歌相册的图可以按宽度要小图；还在本地的那些只有一个地址
        let sized = url.hasPrefix("/api/gallery/media/")
        thumb = sized ? url + "?w=600" : url
        regular = sized ? url + "?w=2400" : url
        full = url
        w = CGFloat((d["width"] as? NSNumber)?.doubleValue ?? 0)
        h = CGFloat((d["height"] as? NSNumber)?.doubleValue ?? 0)
        title = d["title"] as? String ?? ""
        author = ""; authorID = ""; pages = 1; faved = false; link = ""; ai = false; sensitive = false
        type = d["kind"] as? String ?? ""
        mineKind = type
        localKey = d["local_key"] as? String ?? ""
        localSrc = d["local_src"] as? String ?? ""
        tags = []; pageThumb = []; pageReg = []; pageFull = []; ugoira = ""
    }

    init?(wall d: [String: Any], galleryURLs: [String: String], directURLs: [String: String] = [:]) {
        guard let wid = d["id"] as? String, !wid.isEmpty,
              let src = d["src"] as? String, !src.isEmpty else { return nil }
        source = "mine"
        id = "wall:\(wid)"
        stableKey = "wall:\(wid)"
        let gUrl = galleryURLs[wid] ?? ""
        let dBase = directURLs[wid] ?? ""
        let sized = gUrl.hasPrefix("/api/gallery/media/")
        let ociThumb: String
        if sized {
            ociThumb = gUrl + "?w=600"
        } else if src.hasPrefix("/static/nijika/") {
            let clean = src.components(separatedBy: "?").first ?? src
            let enc = GalleryAPI.encodeQueryComponent(clean)
            ociThumb = "/api/gallery/static-thumb?src=\(enc)&w=600"
        } else {
            ociThumb = src
        }
        let ociReg = sized ? gUrl + "?w=2400" : src
        let ociFull = gUrl.isEmpty ? src : gUrl
        if !dBase.isEmpty {
            thumb = dBase + "=w600"
            thumbFallback = ociThumb
            regular = dBase + "=w2400"
            regularFallback = ociReg
            full = dBase + "=d"
            fullFallback = ociFull
        } else {
            thumb = ociThumb
            if ociThumb != ociFull {
                thumbFallback = ociFull
            }
            regular = ociReg
            full = ociFull
        }
        let portrait = (d["portrait"] as? Bool) ?? false
        if portrait {
            w = 1024; h = 1536
        } else {
            // 尊重原图真实 3:2 横屏比例，不再用哈希暴力裁成竖图破坏构图
            w = 1536; h = 1024
        }
        tileAspectOverride = nil
        title = d["name"] as? String ?? wid
        let fullName = d["full_name"] as? String ?? ""
        let cast = d["cast"] as? String ?? ""
        loc = d["loc"] as? String ?? ""
        let tag = d["tag"] as? String ?? ""
        let note = d["note"] as? String ?? ""
        themeID = d["theme_id"] as? String ?? "scenery"
        themeLabel = d["theme_label"] as? String ?? "壁纸"
        var tagList: [String] = []
        if !themeLabel.isEmpty { tagList.append(themeLabel) }
        for part in cast.components(separatedBy: "·") {
            let trimmed = part.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty, !tagList.contains(trimmed) { tagList.append(trimmed) }
        }
        author = ""; authorID = ""; pages = 1; faved = false; link = ""; ai = false; sensitive = false
        type = "wall"; mineKind = "wall"
        localKey = wid
        localSrc = src
        tags = tagList
        searchBlob = [title, fullName, wid, themeLabel, cast, loc, tag, note].filter { !$0.isEmpty }.joined(separator: " ").lowercased()
        pageThumb = []; pageReg = []; pageFull = []; ugoira = ""
    }

    init?(atelier d: [String: Any]) {
        guard let aid = (d["id"] as? NSNumber)?.intValue,
              let url = d["url"] as? String, !url.isEmpty else { return nil }
        source = "mine"
        id = "atelier:\(aid)"
        stableKey = "atelier:\(aid)"
        let thumbUrl = d["thumb_url"] as? String ?? ""
        let ociThumb = thumbUrl.isEmpty ? url : thumbUrl
        let dBase = d["direct_base_url"] as? String ?? ""
        if !dBase.isEmpty {
            thumb = dBase + "=w600"
            thumbFallback = ociThumb
            regular = dBase + "=w2400"
            regularFallback = url
            full = dBase + "=d"
            fullFallback = url
        } else {
            thumb = ociThumb
            regular = url
            full = url
        }
        w = CGFloat((d["width"] as? NSNumber)?.doubleValue ?? 1536)
        h = CGFloat((d["height"] as? NSNumber)?.doubleValue ?? 1024)
        let rawAuthor = d["author"] as? String ?? ""
        isSongArt = (rawAuthor == "song_art")
        let rawTitle = (d["title"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        title = rawTitle.isEmpty ? (isSongArt ? "曲绘" : "画作") : rawTitle
        author = ""; authorID = ""; pages = 1; faved = false; link = ""; ai = false; sensitive = false
        type = "atelier"; mineKind = "atelier"
        localKey = String(aid)
        localSrc = url
        atelierImageID = aid
        searchBlob = "\(title) \(isSongArt ? "曲绘" : "画作")".lowercased()
        tags = []; pageThumb = []; pageReg = []; pageFull = []; ugoira = ""
    }

    init?(drawing d: [String: Any]) {
        guard let did = (d["id"] as? NSNumber)?.intValue,
              let url = d["url"] as? String, !url.isEmpty else { return nil }
        source = "mine"
        id = "draw:\(did)"
        thumb = url; regular = url; full = url
        w = 1536; h = 1024
        let note = (d["note"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let prompt = (d["prompt"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        title = String((note.isEmpty ? (prompt.isEmpty ? "画作 \(did)" : prompt) : note).prefix(40))
        author = ""; authorID = ""; pages = 1; faved = false; link = ""; ai = false; sensitive = false
        type = "draw"; mineKind = "draw"
        localKey = String(did)
        localSrc = url
        atelierImageID = (d["atelier_image_id"] as? NSNumber)?.intValue
        searchBlob = "\(title) 画作".lowercased()
        tags = []; pageThumb = []; pageReg = []; pageFull = []; ugoira = ""
    }

    /// 供原生漫画阅读器复用 ReaderStrip 构造多页章节
    init(mangaChapterKey: String, title: String, pageURLs: [String], aspect: CGFloat = 1.41) {
        source = "manga"
        id = mangaChapterKey
        let first = pageURLs.first ?? ""
        thumb = first
        regular = first
        full = first
        w = 1000
        h = max(100, 1000 * aspect)
        self.title = title
        author = ""
        authorID = ""
        pages = max(1, pageURLs.count)
        faved = false
        link = ""
        ai = false
        sensitive = false
        type = "manga"
        tags = []
        pageThumb = pageURLs
        pageReg = pageURLs
        pageFull = pageURLs
        ugoira = ""
    }

    /// 供「打开本机图片 / 拖拽图片」构造本地图片条目（读取真实像素尺寸与文件体积）
    init?(localFileURL fileURL: URL) {
        guard fileURL.isFileURL else { return nil }
        let ext = fileURL.pathExtension.lowercased()
        let supported: Set<String> = ["png", "jpg", "jpeg", "webp", "heic", "heif", "gif", "tiff", "tif", "bmp", "avif"]
        guard supported.contains(ext) else { return nil }
        let absolute = fileURL.standardizedFileURL.absoluteString
        source = "local"
        mineKind = "local"
        id = absolute
        stableKey = "local:\(fileURL.standardizedFileURL.path)"
        thumb = absolute
        regular = absolute
        full = absolute
        localSrc = fileURL.standardizedFileURL.path
        var pxW: CGFloat = 1200
        var pxH: CGFloat = 900
        if let src = CGImageSourceCreateWithURL(fileURL as CFURL, nil),
           let props = CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [CFString: Any] {
            if let pw = props[kCGImagePropertyPixelWidth] as? CGFloat, pw > 0 { pxW = pw }
            if let ph = props[kCGImagePropertyPixelHeight] as? CGFloat, ph > 0 { pxH = ph }
            if let orient = props[kCGImagePropertyOrientation] as? Int, (5...8).contains(orient) {
                swap(&pxW, &pxH)
            }
        }
        w = pxW
        h = pxH
        title = fileURL.deletingPathExtension().lastPathComponent
        if let bytes = (try? fileURL.resourceValues(forKeys: [.fileSizeKey]).fileSize), bytes > 0 {
            let formatted = ByteCountFormatter.string(fromByteCount: Int64(bytes), countStyle: .file)
            loc = "\(ext.uppercased()) · \(formatted)"
        }
        author = "本机图片"
        authorID = ""
        pages = 1
        faved = false
        link = ""
        ai = false
        sensitive = false
        type = "local"
        tags = []
        pageThumb = []
        pageReg = []
        pageFull = []
        ugoira = ""
    }
}

/// 2026-12-01 与网页版对齐：「我的图」混排、确定性洗牌、7 主题打散与画作去重
enum GalleryMineOrganizer {
    static let defaultThemes: [(id: String, label: String)] = [
        ("nijika", "虹夏日常"), ("kessoku", "结束乐队与喜多"), ("mutsumi", "若叶睦"),
        ("time", "四季与光影"), ("scenery", "风景与动物"), ("film", "画师与胶片"), ("portrait", "竖幅写真"),
    ]

    static func seededShuffle(_ list: [GalleryItem], seed: UInt32) -> [GalleryItem] {
        var arr = list
        guard arr.count > 1 else { return arr }
        var s = seed == 0 ? 1 : seed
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

    static func spreadWallsByTheme(_ walls: [GalleryItem], themes: [(id: String, label: String)]) -> [GalleryItem] {
        var buckets: [String: [GalleryItem]] = [:]
        for w in walls { buckets[w.themeID.isEmpty ? "scenery" : w.themeID, default: []].append(w) }
        let order = themes.isEmpty ? defaultThemes : themes
        var queues = order.compactMap { buckets[$0.id] }.filter { !$0.isEmpty }
        let known = Set(order.map(\.id))
        for (k, v) in buckets where !known.contains(k) && !v.isEmpty { queues.append(v) }
        var out: [GalleryItem] = []
        var idx = 0
        while queues.contains(where: { idx < $0.count }) {
            for q in queues where idx < q.count { out.append(q[idx]) }
            idx += 1
        }
        return out
    }

    static func mergeWorks(works: [GalleryItem], drawings: [GalleryItem], trashed: Set<String>) -> [GalleryItem] {
        let seenAtelier = Set(works.compactMap(\.atelierImageID))
        let extra = drawings.filter { d in
            if trashed.contains(d.mineKind + ":" + d.localKey) { return false }
            if let aid = d.atelierImageID, seenAtelier.contains(aid) { return false }
            return true
        }
        return works + extra
    }

    static func buildAllFeed(walls: [GalleryItem], works: [GalleryItem], songArts: [GalleryItem], themes: [(id: String, label: String)], seed: UInt32) -> [GalleryItem] {
        let wList = seed != 0 ? seededShuffle(walls, seed: seed) : spreadWallsByTheme(walls, themes: themes)
        let kList = seed != 0 ? seededShuffle(works, seed: seed ^ 0x51A7) : works
        let sList = seed != 0 ? seededShuffle(songArts, seed: seed ^ 0x9E37) : songArts
        var out: [GalleryItem] = []
        out.reserveCapacity(wList.count + kList.count + sList.count)
        var wi = 0, ki = 0, si = 0
        if seed == 0 {
            while ki < kList.count, ki < 6 { out.append(kList[ki]); ki += 1 }
        }
        while wi < wList.count || ki < kList.count || si < sList.count {
            for _ in 0..<3 where wi < wList.count { out.append(wList[wi]); wi += 1 }
            if si < sList.count { out.append(sList[si]); si += 1 }
            if ki < kList.count { out.append(kList[ki]); ki += 1 }
            if wi >= wList.count, ki >= kList.count {
                while si < sList.count { out.append(sList[si]); si += 1 }
            }
        }
        return out
    }

    static func match(_ item: GalleryItem, query: String) -> Bool {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !q.isEmpty else { return true }
        return item.searchBlob.contains(q) || item.title.lowercased().contains(q) || item.localKey.lowercased().contains(q)
    }
}

/// 网页版设置里那几项（存在箱庭的 gallery.prefs，各设备共用）。样板只读其中和浏览有关的。
struct GalleryPrefs {
    var columns = 0
    var hideAI = false
    var showSensitive = false
    var badgeAI = true
    var badgeSaved = true
    var privateFav = false
    var dblFav = false
    var mutedWorks: Set<String> = []
    var mutedAuthors: Set<String> = []
    var mutedTags: Set<String> = []
    var mutedAuthorList: [(id: String, name: String)] = []   // 设置菜单里列出来、点一下取消屏蔽
    var recentSearches: [String] = []
    // 多图作品的阅读方式（网页版照 JHenTai 做的那套设置，这里读同一份）
    var readerMode = "hlist"     // scroll 上下连续 / hlist 左右连续 / 其余按单页翻
    var readerGap = "small"
    var readerFit = "width"
    var readerWidth = "100"
    var readerAuto = "3"       // 自动翻页间隔（秒）
    var readerFirstAlone = true // 双页时封面单独一页

    init() {}
    init(_ d: [String: Any]) {
        columns = (d["columns"] as? NSNumber)?.intValue ?? 0
        hideAI = d["hide_ai"] as? Bool ?? false
        showSensitive = d["show_sensitive"] as? Bool ?? false
        badgeAI = d["badge_ai"] as? Bool ?? true
        badgeSaved = d["badge_saved"] as? Bool ?? true
        privateFav = d["private_fav"] as? Bool ?? false
        dblFav = d["dbl_fav"] as? Bool ?? false
        mutedWorks = Set(d["muted_works"] as? [String] ?? [])
        mutedAuthors = Set((d["muted_authors"] as? [[String: Any]] ?? []).compactMap { $0["id"] as? String })
        mutedTags = Set(d["muted_tags"] as? [String] ?? [])
        mutedAuthorList = (d["muted_authors"] as? [[String: Any]] ?? []).compactMap { a in
            (a["id"] as? String).map { ($0, a["name"] as? String ?? $0) }
        }
        recentSearches = d["recent_searches"] as? [String] ?? []
        readerMode = d["reader_mode"] as? String ?? "hlist"
        readerGap = d["reader_gap"] as? String ?? "small"
        readerFit = d["reader_fit"] as? String ?? "width"
        readerWidth = d["reader_width"] as? String ?? "100"
        readerAuto = d["reader_auto"] as? String ?? "3"
        readerFirstAlone = d["reader_first_alone"] as? Bool ?? true
    }

    /// 这件作品是不是两页并排看
    func readsAsDouble(_ it: GalleryItem) -> Bool {
        it.pageCount > 1 && (readerMode == "double" || readerMode == "double_rtl")
    }

    /// 双页的分组：封面单独一页（可关），之后两两一组。和网页版阅读器同一个分法
    func spreads(_ it: GalleryItem) -> [[Int]] {
        var out: [[Int]] = []
        var i = 0
        if readerFirstAlone, it.pageCount > 0 { out.append([0]); i = 1 }
        while i < it.pageCount {
            out.append(i + 1 < it.pageCount ? [i, i + 1] : [i])
            i += 2
        }
        return out
    }

    /// 这件作品是不是用连续阅读（多页，且设置是上下连续或左右连续）
    func readsAsStrip(_ it: GalleryItem) -> Bool {
        it.pageCount > 1 && (readerMode == "hlist" || readerMode == "scroll")
    }

    func hides(_ it: GalleryItem, inR18: Bool) -> Bool {
        if hideAI, it.ai { return true }
        if !showSensitive, !inR18, it.sensitive { return true }
        if mutedWorks.contains(it.key) { return true }
        if !it.authorID.isEmpty, mutedAuthors.contains(it.source + ":" + it.authorID) { return true }
        if !mutedTags.isEmpty, it.tags.contains(where: mutedTags.contains) { return true }
        return false
    }
}

struct GalleryError: Error, LocalizedError {
    let message: String
    let status: Int
    var errorDescription: String? { message }
}

/// 箱庭接口。
/// - 旧壳（clients/mac）通过扩展把 WKWebView cookie 拷进 HTTPCookieStorage.shared；
/// - 独立端（clients/gallery-mac）通过 authProvider 注入会话（M1 为接口桩，M2 接 Passkey / OIDC）。
final class GalleryAPI {
    static let shared = GalleryAPI()
    let session: URLSession
    private let authLock = NSLock()
    private var _authProvider: (any GalleryAuthSessionProvider)?

    var authProvider: (any GalleryAuthSessionProvider)? {
        get { authLock.withLock { _authProvider } }
        set {
            authLock.withLock { _authProvider = newValue }
            syncImageAuth(provider: newValue)
        }
    }

    var effectiveBaseURL: URL { authProvider?.baseURL ?? galleryBase }

    private init() {
        let cfg = URLSessionConfiguration.default
        cfg.httpCookieStorage = .shared
        cfg.httpMaximumConnectionsPerHost = 16
        cfg.timeoutIntervalForRequest = 30
        session = URLSession(configuration: cfg)
    }

    func syncImageAuth() {
        syncImageAuth(provider: authProvider)
    }

    private func syncImageAuth(provider: (any GalleryAuthSessionProvider)?) {
        guard let provider else {
            SDWebImageDownloader.shared.requestModifier = nil
            return
        }
        SDWebImageDownloader.shared.requestModifier = SDWebImageDownloaderRequestModifier { [weak provider] request in
            guard let provider else { return request }
            var req = request
            provider.decorateRequest(&req)
            return req
        }
    }

    func authorizedRequest(for url: URL) -> URLRequest {
        var req = URLRequest(url: url)
        authProvider?.decorateRequest(&req)
        return req
    }

    private static let queryAllowed = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
    static func qs(_ pairs: [(String, String)]) -> String {
        pairs.map { $0.0 + "=" + ($0.1.addingPercentEncoding(withAllowedCharacters: queryAllowed) ?? "") }.joined(separator: "&")
    }

    func url(_ path: String) -> URL? {
        if path.hasPrefix("http") || path.hasPrefix("file://") {
            return URL(string: path)
        }
        return URL(string: path, relativeTo: effectiveBaseURL)?.absoluteURL
    }

    func json(_ path: String, method: String = "GET", body: [String: Any]? = nil) async throws -> [String: Any] {
        guard let u = url(path) else { throw GalleryError(message: "地址不对", status: 0) }
        var req = authorizedRequest(for: u)
        req.httpMethod = method
        req.cachePolicy = .reloadIgnoringLocalCacheData
        let baseStr = effectiveBaseURL.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        if method != "GET" {
            // 服务器对带 cookie 的写请求查同源
            req.setValue(baseStr, forHTTPHeaderField: "Origin")
            req.setValue(baseStr + "/", forHTTPHeaderField: "Referer")
        }
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        let data: Data, resp: URLResponse
        do { (data, resp) = try await session.data(for: req) } catch {
            if (error as? URLError)?.code == .cancelled || error is CancellationError { throw error }
            throw GalleryError(message: "连不上箱庭", status: 0)
        }
        let status = (resp as? HTTPURLResponse)?.statusCode ?? 0
        let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
        guard (200..<400).contains(status) else {
            let detail = obj["detail"] as? String ?? obj["error"] as? String ?? (status == 0 ? "响应异常" : "箱庭返回 \(status)")
            throw GalleryError(message: status == 401 ? "还没登录箱庭" : detail, status: status)
        }
        return obj
    }

    static func encodeQueryComponent(_ raw: String) -> String {
        var allowed = CharacterSet.urlQueryAllowed
        allowed.remove(charactersIn: "&=+#")
        return raw.addingPercentEncoding(withAllowedCharacters: allowed) ?? raw
    }

    /// Pinterest 静态图（`i.pinimg.com`）在部分网络直连不稳定，返回 `/api/gallery/px?u=...` 代理兜底地址。
    func proxyFallbackURL(for rawURL: URL) -> URL? {
        guard rawURL.scheme?.lowercased() == "https",
              rawURL.host?.lowercased() == "i.pinimg.com" else { return nil }
        let encoded = Self.encodeQueryComponent(rawURL.absoluteString)
        return url("/api/gallery/px?u=\(encoded)")
    }

    func proxyFallbackURL(for rawPath: String) -> URL? {
        guard let parsed = url(rawPath) else { return nil }
        return proxyFallbackURL(for: parsed)
    }
}

/// 图片的下载、磁盘和内存缓存、后台解码、缩到显示尺寸，全部交给 SDWebImage（MIT，Apple 平台上用得最多的图片库）。
/// 这里只是薄薄一层：把箱庭的相对地址变成网址、带上会话 cookie、记住每张图内存里最大的那份好拿来垫底。
/// 第一、二版这里是自己写的下载去重和解码缓存，2026-11-18 按用户「不要自己造轮子 去找找开源项目」换掉。
final class GalleryImages {
    static let shared = GalleryImages()

    private final class Best {
        let key: String
        let maxPixel: Int   // 0 = 原尺寸
        init(_ key: String, _ maxPixel: Int) { self.key = key; self.maxPixel = maxPixel }
    }
    private let best = NSCache<NSString, Best>()
    /// 直接缓存已解码好的 CGImage，滚动命中内存时零主线程解码开销
    private let cgCache = NSCache<NSString, CGImage>()
    private let manager = SDWebImageManager.shared
    private static let options: SDWebImageOptions = [.handleCookies, .retryFailed, .continueInBackground]

    private init() {
        let cfg = SDImageCache.shared.config
        cfg.maxDiskSize = 2 << 30               // 图片地址内容不变：磁盘上留 2GB
        // 静态图由 cgCache 单份持内存，SDImageCache 仅留 32MB 给动图，杜绝双份 128MB 重复占内存
        cfg.maxMemoryCost = 32 << 20
        cfg.maxDiskAge = 60 * 60 * 24 * 30
        cgCache.totalCostLimit = 128 << 20
        cgCache.countLimit = 220
        SDWebImageDownloader.shared.config.maxConcurrentDownloads = 24
        SDWebImageDownloader.shared.config.downloadTimeout = 30
        // 动图解码：动态 WebP + GIF
        SDImageCodersManager.shared.addCoder(SDImageAWebPCoder.shared)
        SDImageCodersManager.shared.addCoder(SDImageGIFCoder.shared)
    }

    private func context(_ maxPixel: Int, cacheID: String = "") -> [SDWebImageContextOption: Any] {
        var ctx: [SDWebImageContextOption: Any] = [
            // 静态图只落盘给 SDWebImage，内存只存 cgCache 一份解码后的 CGImage
            .storeCacheType: SDImageCacheType.disk.rawValue,
        ]
        if maxPixel > 0 {
            // 直接解成要显示的大小（长边不超过 maxPixel），不把几千像素的原图整张解进内存
            ctx[.imageThumbnailPixelSize] = CGSize(width: maxPixel, height: maxPixel)
            ctx[.imagePreserveAspectRatio] = true
        }
        if !cacheID.isEmpty {
            // 谷歌直链每小时轮换：按固定图号落盘和进内存，看过一次的图以后永不重复下载
            let stable = "hk-img://\(cacheID)"
            ctx[.cacheKeyFilter] = SDWebImageCacheKeyFilter { _ in stable }
        }
        return ctx
    }

    private func memory(_ key: String) -> CGImage? {
        cgCache.object(forKey: key as NSString)
    }

    private func storeCG(_ cg: CGImage, forKey key: String) {
        let cost = max(1, cg.bytesPerRow * cg.height)
        cgCache.setObject(cg, forKey: key as NSString, cost: cost)
    }

    /// 本地离线图解码（ImageIO，支持按 maxPixel 降采样）
    static func decodeLocalImage(at url: URL, maxPixel: Int) -> CGImage? {
        guard let src = CGImageSourceCreateWithURL(url as CFURL, nil) else { return nil }
        if maxPixel > 0 {
            let opts: [CFString: Any] = [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceThumbnailMaxPixelSize: maxPixel,
                kCGImageSourceShouldCacheImmediately: true,
            ]
            if let thumb = CGImageSourceCreateThumbnailAtIndex(src, 0, opts as CFDictionary) {
                return thumb
            }
        }
        let opts: [CFString: Any] = [kCGImageSourceShouldCacheImmediately: true]
        return CGImageSourceCreateImageAtIndex(src, 0, opts as CFDictionary)
    }

    /// 内存里有没有够大的一份（纯内存 O(1) 命中，不触发主线程解码）
    func cached(_ logicalKey: String, maxPixel: Int) -> CGImage? {
        guard let b = best.object(forKey: logicalKey as NSString) else { return nil }
        guard b.maxPixel == 0 || (maxPixel > 0 && b.maxPixel >= maxPixel) else { return nil }
        return memory(b.key)
    }

    /// 不管多大，有就先拿来垫着
    func anyCached(_ logicalKey: String) -> CGImage? {
        best.object(forKey: logicalKey as NSString).flatMap { memory($0.key) }
    }

    private func fetchOne(_ path: String, cacheID: String, maxPixel: Int) async -> (CGImage, String)? {
        guard let url = GalleryAPI.shared.url(path) else { return nil }
        if url.isFileURL {
            let key = "file://\(url.path)#\(maxPixel)"
            if let cg = memory(key) { return (cg, key) }
            let cg: CGImage? = await Task.detached(priority: .userInitiated) {
                Self.decodeLocalImage(at: url, maxPixel: maxPixel)
            }.value
            guard let cg, !Task.isCancelled else { return nil }
            storeCG(cg, forKey: key)
            return (cg, key)
        }
        let ctx = context(maxPixel, cacheID: cacheID)
        let key = manager.cacheKey(for: url, context: ctx) ?? url.absoluteString
        if let cg = memory(key) { return (cg, key) }
        // SDWebImage 在取消时可能把完成回调叫不止一次；续体只能交一次，多交会直接崩（2026-11-18 快速切分类时崩过）
        final class Box: @unchecked Sendable {
            private let lock = NSLock()
            private var op: SDWebImageCombinedOperation?
            private var cancelled = false
            private var done: CheckedContinuation<NSImage?, Never>?
            func arm(_ c: CheckedContinuation<NSImage?, Never>) { lock.lock(); done = c; lock.unlock() }
            func setOp(_ operation: SDWebImageCombinedOperation?) {
                lock.lock()
                if cancelled {
                    lock.unlock()
                    operation?.cancel()
                    return
                }
                op = operation
                lock.unlock()
            }
            func cancel() {
                lock.lock()
                cancelled = true
                let active = op
                op = nil
                let c = done
                done = nil
                lock.unlock()
                active?.cancel()
                c?.resume(returning: nil)
            }
            func finish(_ image: NSImage?) {
                lock.lock(); let c = done; done = nil; op = nil; lock.unlock()
                c?.resume(returning: image)
            }
        }
        let box = Box()
        let image: NSImage? = await withTaskCancellationHandler {
            await withCheckedContinuation { (done: CheckedContinuation<NSImage?, Never>) in
                box.arm(done)
                if Task.isCancelled { box.finish(nil); return }
                let operation = manager.loadImage(with: url, options: Self.options, context: ctx, progress: nil) { image, _, _, _, finished, _ in
                    if finished { box.finish(image) }
                }
                box.setOp(operation)
            }
        } onCancel: {
            box.cancel()
        }
        guard let image, !Task.isCancelled else { return nil }
        let cg: CGImage? = await Task.detached(priority: .userInitiated) {
            image.cgImage(forProposedRect: nil, context: nil, hints: nil)
        }.value
        guard let cg, !Task.isCancelled else { return nil }
        storeCG(cg, forKey: key)
        return (cg, key)
    }

    /// 构建按优先级排序的图片候选地址列表：主地址 → Pinterest 代理兜底 → 显式回退地址 → 显式回退的代理兜底。
    static func candidatePaths(primary: String, fallback: String) -> [String] {
        var out: [String] = []
        func appendUnique(_ raw: String) {
            guard !raw.isEmpty, !out.contains(raw) else { return }
            out.append(raw)
        }
        appendUnique(primary)
        if let proxy = GalleryAPI.shared.proxyFallbackURL(for: primary)?.absoluteString {
            appendUnique(proxy)
        }
        appendUnique(fallback)
        if !fallback.isEmpty, let fbProxy = GalleryAPI.shared.proxyFallbackURL(for: fallback)?.absoluteString {
            appendUnique(fbProxy)
        }
        return out
    }

    func load(_ path: String, fallback: String = "", cacheID: String = "", maxPixel: Int) async -> CGImage? {
        let logicalKey = cacheID.isEmpty ? path : cacheID
        if let hit = cached(logicalKey, maxPixel: maxPixel) { return hit }
        for candidate in Self.candidatePaths(primary: path, fallback: fallback) {
            if Task.isCancelled { return nil }
            if let (cg, key) = await fetchOne(candidate, cacheID: cacheID, maxPixel: maxPixel) {
                updateBest(path: logicalKey, key: key, maxPixel: maxPixel)
                return cg
            }
        }
        return nil
    }

    private func updateBest(path: String, key: String, maxPixel: Int) {
        let old = best.object(forKey: path as NSString)
        if old == nil || (old!.maxPixel != 0 && (maxPixel == 0 || maxPixel > old!.maxPixel)) || memory(old!.key) == nil {
            best.setObject(Best(key, maxPixel), forKey: path as NSString)
        }
    }

    /// 预热即将滚入视口的缩略图到内存 CGImage 缓存，返回可取消的任务句柄以便滚离或切换分类时立即中止
    @discardableResult
    func prefetchThumb(_ path: String, fallback: String = "", cacheID: String = "", maxPixel: Int) -> Task<Void, Never>? {
        let logicalKey = cacheID.isEmpty ? path : cacheID
        if cached(logicalKey, maxPixel: maxPixel) != nil { return nil }
        return Task(priority: .utility) { [weak self] in
            guard !Task.isCancelled else { return }
            _ = await self?.load(path, fallback: fallback, cacheID: cacheID, maxPixel: maxPixel)
        }
    }

    /// 只把数据拉进磁盘缓存
    func warm(_ path: String) {
        guard let url = GalleryAPI.shared.url(path) else { return }
        SDWebImagePrefetcher.shared.options = [.handleCookies, .lowPriority]
        SDWebImagePrefetcher.shared.context = [
            .storeCacheType: SDImageCacheType.disk.rawValue,
            .imageForceDecodePolicy: SDImageForceDecodePolicy.never.rawValue,
        ]
        SDWebImagePrefetcher.shared.prefetchURLs([url])
    }

    /// 解码尺寸归到几档，列数微调时不用重新解
    static func bucket(_ px: CGFloat) -> Int {
        for b in [240, 360, 480, 640, 800, 1024, 1280, 1600, 2048, 2880, 3840] where CGFloat(b) >= px { return b }
        return 0
    }
}

/// 动画一律短、不回弹、不挡操作。用户 2026-11-18 说第一版「动画太油腻拖沓」：那版点开用了带回弹的弹簧，
/// 要等弹簧完全停稳才放开操作，翻页动画没走完也不接下一次按键。时长和曲线跟网页版的 --dur-1 / --dur-2、--ease-snappy 对齐。
enum GalleryMotion {
    static let quick: TimeInterval = 0.12      // 工具条显隐、按压
    static let move: TimeInterval = 0.16       // 翻页、回位
    static let hero: TimeInterval = 0.22       // 点开 / 关掉
    static var ease: CAMediaTimingFunction { CAMediaTimingFunction(controlPoints: 0.22, 1, 0.36, 1) }
}

enum GalleryTheme {
    static var isLight = false

    static let darkInk = NSColor(srgbRed: 0.067, green: 0.067, blue: 0.063, alpha: 1)       // 暖黑 #111110（画境深色）
    static let lightPaper = NSColor(srgbRed: 0.965, green: 0.957, blue: 0.941, alpha: 1)    // 暖纸 #F6F4F0（现代浅色）
    static let rose = NSColor(srgbRed: 0.882, green: 0.114, blue: 0.282, alpha: 1)          // 玫红 #E11D48，只给收藏
    static let unreadDot = NSColor(srgbRed: 0.941, green: 0.659, blue: 0.204, alpha: 1)     // 暖琥珀未读点

    static var ink: NSColor { isLight ? lightPaper : darkInk }
    static var viewerBackdrop: NSColor {
        isLight ? lightPaper : NSColor(srgbRed: 0.035, green: 0.035, blue: 0.032, alpha: 1)
    }
    static var glass: NSColor {
        isLight
            ? NSColor(srgbRed: 0.992, green: 0.988, blue: 0.980, alpha: 0.84)
            : NSColor(srgbRed: 0.086, green: 0.082, blue: 0.075, alpha: 0.68)
    }
    static var glassBorder: NSColor {
        isLight
            ? NSColor(srgbRed: 0.110, green: 0.106, blue: 0.098, alpha: 0.13)
            : NSColor.white.withAlphaComponent(0.11)
    }
    static var glassShadow: NSColor {
        isLight
            ? NSColor(srgbRed: 0.110, green: 0.100, blue: 0.085, alpha: 0.09)
            : NSColor.black.withAlphaComponent(0.28)
    }
    static var glassMaterial: NSVisualEffectView.Material { isLight ? .popover : .hudWindow }
    static var appearance: NSAppearance? { NSAppearance(named: isLight ? .aqua : .darkAqua) }

    static var textPrimary: NSColor {
        isLight
            ? NSColor(srgbRed: 0.110, green: 0.106, blue: 0.098, alpha: 1)                   // #1C1B19
            : NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 1)                  // #F3F0EA
    }
    static var textSecondary: NSColor {
        isLight
            ? NSColor(srgbRed: 0.290, green: 0.271, blue: 0.243, alpha: 1)                  // #4A453E
            : NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 0.66)
    }
    static var textMuted: NSColor {
        isLight
            ? NSColor(srgbRed: 0.431, green: 0.404, blue: 0.373, alpha: 0.78)               // #6E675F
            : NSColor.white.withAlphaComponent(0.42)
    }
    static var pillActiveFill: NSColor {
        isLight ? .white : NSColor.white.withAlphaComponent(0.15)
    }
    static var pillActiveBorder: NSColor {
        isLight ? NSColor(srgbRed: 0.110, green: 0.106, blue: 0.098, alpha: 0.08) : .clear
    }
    static var pillHoverFill: NSColor {
        isLight
            ? NSColor(srgbRed: 0.110, green: 0.106, blue: 0.098, alpha: 0.06)
            : NSColor.white.withAlphaComponent(0.09)
    }
    static var pillPressedFill: NSColor {
        isLight
            ? NSColor(srgbRed: 0.110, green: 0.106, blue: 0.098, alpha: 0.12)
            : NSColor.white.withAlphaComponent(0.20)
    }
    static var topbarActiveAccent: NSColor {
        isLight
            ? NSColor(srgbRed: 0.706, green: 0.325, blue: 0.035, alpha: 1)                  // #B45309
            : NSColor(srgbRed: 0.961, green: 0.761, blue: 0.420, alpha: 1)                  // #F5C26B
    }
    static var topbarActiveBg: NSColor {
        isLight
            ? NSColor(srgbRed: 0.110, green: 0.106, blue: 0.098, alpha: 0.08)
            : NSColor.white.withAlphaComponent(0.14)
    }
    static var tilePlaceholder: NSColor {
        isLight
            ? NSColor(srgbRed: 0.110, green: 0.106, blue: 0.098, alpha: 0.055)
            : NSColor.white.withAlphaComponent(0.045)
    }
    static var selectedRing: NSColor {
        isLight ? NSColor(srgbRed: 0.110, green: 0.106, blue: 0.098, alpha: 1) : NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 1)
    }
    static var scrimTop: NSColor {
        isLight
            ? NSColor(srgbRed: 0.965, green: 0.957, blue: 0.941, alpha: 0.28)
            : NSColor(srgbRed: 0.067, green: 0.067, blue: 0.063, alpha: 0.42)
    }
    static var scrimBottom: NSColor {
        isLight
            ? NSColor(srgbRed: 0.965, green: 0.957, blue: 0.941, alpha: 0)
            : NSColor(srgbRed: 0.067, green: 0.067, blue: 0.063, alpha: 0)
    }
    static var sliderTrack: NSColor {
        isLight
            ? NSColor(srgbRed: 0.110, green: 0.106, blue: 0.098, alpha: 0.15)
            : NSColor.white.withAlphaComponent(0.20)
    }
    static var sliderFill: NSColor {
        isLight
            ? NSColor(srgbRed: 0.110, green: 0.106, blue: 0.098, alpha: 0.88)
            : NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 0.92)
    }
    static var destructiveText: NSColor {
        isLight
            ? NSColor(srgbRed: 0.769, green: 0.153, blue: 0.114, alpha: 1)
            : NSColor(srgbRed: 1.0, green: 0.412, blue: 0.380, alpha: 1)
    }
    static var destructiveFill: NSColor {
        isLight
            ? NSColor(srgbRed: 0.769, green: 0.153, blue: 0.114, alpha: 1)
            : NSColor(srgbRed: 0.863, green: 0.231, blue: 0.212, alpha: 1)
    }
    static var searchBackdrop: NSColor {
        isLight
            ? NSColor(srgbRed: 0.110, green: 0.094, blue: 0.078, alpha: 0.18)
            : NSColor.black.withAlphaComponent(0.34)
    }
    static var detailSurface: NSColor {
        isLight
            ? lightPaper
            : NSColor(srgbRed: 0.078, green: 0.078, blue: 0.071, alpha: 1)                   // #141412
    }
    static var detailDivider: NSColor {
        isLight
            ? NSColor(srgbRed: 0.110, green: 0.106, blue: 0.098, alpha: 0.09)
            : NSColor.white.withAlphaComponent(0.08)
    }
    static var chipFill: NSColor {
        isLight
            ? NSColor(srgbRed: 0.110, green: 0.106, blue: 0.098, alpha: 0.055)
            : NSColor.white.withAlphaComponent(0.075)
    }
    static var chipHover: NSColor {
        isLight
            ? NSColor(srgbRed: 0.110, green: 0.106, blue: 0.098, alpha: 0.11)
            : NSColor.white.withAlphaComponent(0.14)
    }
    static var chipBorder: NSColor {
        isLight
            ? NSColor(srgbRed: 0.110, green: 0.106, blue: 0.098, alpha: 0.08)
            : NSColor.white.withAlphaComponent(0.09)
    }
    static var primaryActionFill: NSColor {
        isLight
            ? NSColor(srgbRed: 0.110, green: 0.106, blue: 0.098, alpha: 1)
            : NSColor(srgbRed: 0.953, green: 0.941, blue: 0.918, alpha: 1)
    }
    static var primaryActionText: NSColor {
        isLight ? lightPaper : darkInk
    }

    static let tileRadius: CGFloat = 12
    static let gap: CGFloat = 4
}

/// 桌面壁纸存储与格式转换工具：
/// - 统一把 `.webp`、无后缀图及其他非 JPEG/PNG 格式转码为 macOS 桌面稳妥兼容的 `.png`/`.jpg`；
/// - 写入新壁纸后自动清理 `Wallpapers/` 下的历史旧文件（保留最近 5 张及各屏正在使用的壁纸）。
enum GalleryWallpaperStorage {
    static func sniffFormat(_ data: Data) -> String? {
        guard data.count >= 12 else { return nil }
        let b = [UInt8](data.prefix(12))
        if b[0] == 0xFF && b[1] == 0xD8 && b[2] == 0xFF { return "jpg" }
        if b[0] == 0x89 && b[1] == 0x50 && b[2] == 0x4E && b[3] == 0x47 { return "png" }
        if b[0] == 0x52 && b[1] == 0x49 && b[2] == 0x46 && b[3] == 0x46 &&
           b[8] == 0x57 && b[9] == 0x45 && b[10] == 0x42 && b[11] == 0x50 { return "webp" }
        if b[0] == 0x47 && b[1] == 0x49 && b[2] == 0x46 && b[3] == 0x38 { return "gif" }
        return nil
    }

    static func prepareWallpaperData(_ rawData: Data) throws -> (data: Data, ext: String) {
        let sniffed = sniffFormat(rawData)
        if sniffed == "jpg" || sniffed == "png" {
            return (rawData, sniffed!)
        }
        let cgImage: CGImage?
        if let src = CGImageSourceCreateWithData(rawData as CFData, nil),
           let cg = CGImageSourceCreateImageAtIndex(src, 0, nil) {
            cgImage = cg
        } else if let decoded = SDImageCodersManager.shared.decodedImage(with: rawData, options: nil),
                  let cg = decoded.cgImage(forProposedRect: nil, context: nil, hints: nil) {
            cgImage = cg
        } else {
            cgImage = nil
        }
        guard let cgImage else {
            throw GalleryError(message: "无法解析壁纸图片格式", status: 0)
        }
        let rep = NSBitmapImageRep(cgImage: cgImage)
        let pixels = cgImage.width * cgImage.height
        if pixels > 12_000_000,
           let jpg = rep.representation(using: .jpeg, properties: [.compressionFactor: 0.94]) {
            return (jpg, "jpg")
        }
        if let png = rep.representation(using: .png, properties: [:]) {
            return (png, "png")
        }
        if let jpg = rep.representation(using: .jpeg, properties: [.compressionFactor: 0.94]) {
            return (jpg, "jpg")
        }
        throw GalleryError(message: "壁纸图片转码失败", status: 0)
    }

    static func pruneOldWallpapers(in dir: URL, keeping keepCount: Int = 5, protectedURLs: Set<URL> = []) {
        let fm = FileManager.default
        guard let files = try? fm.contentsOfDirectory(
            at: dir,
            includingPropertiesForKeys: [.contentModificationDateKey, .creationDateKey],
            options: [.skipsHiddenFiles]
        ) else { return }
        let protectedPaths = Set(protectedURLs.map { $0.standardizedFileURL.path })
        let sorted = files.sorted { a, b in
            let da = (try? a.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
            let db = (try? b.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
            return da > db
        }
        var kept = sorted.reduce(0) { $0 + (protectedPaths.contains($1.standardizedFileURL.path) ? 1 : 0) }
        for file in sorted {
            if protectedPaths.contains(file.standardizedFileURL.path) {
                continue
            }
            if kept < keepCount {
                kept += 1
            } else {
                try? fm.removeItem(at: file)
            }
        }
    }
}
