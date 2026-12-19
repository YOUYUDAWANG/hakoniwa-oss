import CoreGraphics
import Foundation
import JavaScriptCore

struct GalleryIOSTagItem: Identifiable, Equatable, Hashable, Sendable {
    var id: String { name }
    let name: String
    let translated: String

    var displayText: String {
        if !translated.isEmpty && translated.caseInsensitiveCompare(name) != .orderedSame {
            return "\(name) · \(translated)"
        }
        return name
    }
}

struct GalleryIOSPinterestBoard: Identifiable, Equatable, Sendable {
    let id: String
    let name: String
    let count: Int
}

struct GalleryIOSAuthorInfo: Equatable, Sendable {
    let id: String
    let name: String
    let avatar: String
    var followed: Bool
    let comment: String
    let totalIllusts: Int
    let totalManga: Int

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
        self.name = (d["name"] as? String) ?? ""
        self.avatar = (d["avatar"] as? String) ?? ""
        self.followed = (d["followed"] as? Bool) ?? false
        self.comment = (d["comment"] as? String) ?? ""
        self.totalIllusts = (d["total_illusts"] as? NSNumber)?.intValue ?? 0
        self.totalManga = (d["total_manga"] as? NSNumber)?.intValue ?? 0
    }
}

struct GalleryIOSItem: Identifiable, Equatable, Sendable {
    let source: String
    let rawID: String
    var id: String { "\(source):\(rawID)" }

    let title: String
    let author: String
    let authorID: String
    let authorAvatar: String
    var authorFollowed: Bool
    let createDate: String
    let caption: String
    let width: CGFloat
    let height: CGFloat
    let defaultAspectRatio: CGFloat
    let thumb: String
    let thumbFallback: String
    let regular: String
    let regularFallback: String
    let full: String
    let fullFallback: String
    let pageThumbs: [String]
    let pageSrcs: [String]
    let pageRegs: [String]
    let pageFulls: [String]
    let tags: [GalleryIOSTagItem]
    let link: String
    let isAI: Bool
    let isSensitive: Bool
    var isFaved: Bool
    let type: String
    let ugoira: String
    let mineKind: String
    let localKey: String
    let atelierImageID: Int?
    let themeID: String
    let themeLabel: String
    let locationNote: String
    let stableKey: String
    let searchBlob: String

    var isRemote: Bool { source != "mine" && source != "local" && source != "manga" }
    var hasKnownDimensions: Bool { width > 0 && height > 0 }
    var pageCount: Int { max(1, max(pageRegs.count, max(pageFulls.count, max(pageThumbs.count, pageSrcs.count)))) }

    var aspectRatio: CGFloat {
        guard width > 0, height > 0 else { return defaultAspectRatio }
        return min(1.85, max(0.45, width / height))
    }

    func cacheID(_ role: String, page: Int = 0) -> String {
        guard !stableKey.isEmpty else { return "" }
        return page == 0 ? "\(stableKey):\(role)" : "\(stableKey):\(role):p\(page)"
    }

    func thumbURL(page: Int) -> String {
        if page >= 0, page < pageThumbs.count, !pageThumbs[page].isEmpty { return pageThumbs[page] }
        if page >= 0, page < pageSrcs.count, !pageSrcs[page].isEmpty { return pageSrcs[page] }
        return thumb
    }

    func regularURL(page: Int) -> String {
        if page >= 0, page < pageRegs.count, !pageRegs[page].isEmpty { return pageRegs[page] }
        if page >= 0, page < pageSrcs.count, !pageSrcs[page].isEmpty { return pageSrcs[page] }
        if page >= 0, page < pageFulls.count, !pageFulls[page].isEmpty { return pageFulls[page] }
        if page == 0, !regular.isEmpty { return regular }
        return thumbURL(page: page)
    }

    func fullURL(page: Int) -> String {
        if page >= 0, page < pageFulls.count, !pageFulls[page].isEmpty { return pageFulls[page] }
        if page == 0, !full.isEmpty { return full }
        return regularURL(page: page)
    }

    private static func nonEmpty(_ value: Any?) -> String? {
        guard let str = value as? String else { return nil }
        let trimmed = str.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    init?(remote d: [String: Any]) {
        guard let rawID = d["id"].map({ "\($0)" }), !rawID.isEmpty else { return nil }
        let src = Self.nonEmpty(d["source"]) ?? "pixiv"
        let t = Self.nonEmpty(d["thumb"]) ?? Self.nonEmpty(d["src"]) ?? ""
        let r = Self.nonEmpty(d["regular"]) ?? Self.nonEmpty(d["src"]) ?? t
        let f = Self.nonEmpty(d["full"]) ?? r
        guard !t.isEmpty || !r.isEmpty else { return nil }

        self.source = src
        self.rawID = rawID
        // 后端 gallery_sources.py 返回字段为 "name"，同时兼容 "title"
        self.title = Self.nonEmpty(d["name"]) ?? Self.nonEmpty(d["title"]) ?? ""
        self.author = (d["author"] as? String) ?? ""
        self.authorID = (d["author_id"] as? String) ?? ""
        self.authorAvatar = (d["author_avatar"] as? String) ?? ""
        self.authorFollowed = (d["author_followed"] as? Bool) ?? false
        self.createDate = (d["create_date"] as? String) ?? ""
        self.caption = (d["caption"] as? String) ?? ""
        self.width = CGFloat((d["w"] as? NSNumber)?.doubleValue ?? 0)
        self.height = CGFloat((d["h"] as? NSNumber)?.doubleValue ?? 0)
        self.defaultAspectRatio = 0.78
        self.thumb = t
        self.thumbFallback = ""
        self.regular = r
        self.regularFallback = ""
        self.full = f
        self.fullFallback = ""
        self.pageThumbs = (d["page_thumb"] as? [String]) ?? []
        self.pageSrcs = (d["page_src"] as? [String]) ?? []
        self.pageRegs = (d["page_reg"] as? [String]) ?? []
        self.pageFulls = (d["page_full"] as? [String]) ?? []
        if let rawTagItems = d["tag_items"] as? [[String: Any]], !rawTagItems.isEmpty {
            self.tags = rawTagItems.compactMap { item in
                guard let name = item["name"] as? String, !name.isEmpty else { return nil }
                return GalleryIOSTagItem(name: name, translated: (item["translated"] as? String) ?? "")
            }
        } else {
            self.tags = ((d["tags"] as? [String]) ?? []).map { GalleryIOSTagItem(name: $0, translated: "") }
        }
        self.link = (d["link"] as? String) ?? ""
        self.isAI = (d["ai"] as? Bool) ?? false
        self.isSensitive = (d["sensitive"] as? Bool) ?? false
        self.isFaved = (d["faved"] as? Bool) ?? false
        self.type = (d["type"] as? String) ?? ""
        self.ugoira = (d["ugoira"] as? String) ?? ""
        self.mineKind = ""
        self.localKey = ""
        self.atelierImageID = nil
        self.themeID = ""
        self.themeLabel = ""
        self.locationNote = ""
        self.stableKey = "\(src):\(rawID)"
        self.searchBlob = [self.title, self.author].filter { !$0.isEmpty }.joined(separator: " ").lowercased()
    }

    init?(wall d: [String: Any], galleryURLs: [String: String], directURLs: [String: String]) {
        guard let wid = d["id"] as? String, !wid.isEmpty,
              let src = d["src"] as? String, !src.isEmpty else { return nil }
        let direct = directURLs[wid] ?? ""
        let oci = galleryURLs[wid] ?? ""
        let portrait = (d["portrait"] as? Bool) ?? false

        self.source = "mine"
        self.rawID = "wall:\(wid)"
        self.title = Self.nonEmpty(d["name"]) ?? Self.nonEmpty(d["full_name"]) ?? wid
        self.author = (d["cast"] as? String) ?? ""
        self.authorID = ""
        self.authorAvatar = ""
        self.authorFollowed = false
        self.createDate = ""
        self.caption = (d["note"] as? String) ?? ""
        // 真实像素未知时不伪造 1600x900 尺寸，瀑布流按真实横竖比例展示不暴力裁切
        self.width = CGFloat((d["width"] as? NSNumber)?.doubleValue ?? 0)
        self.height = CGFloat((d["height"] as? NSNumber)?.doubleValue ?? 0)
        self.defaultAspectRatio = portrait ? (2.0 / 3.0) : (3.0 / 2.0)
        if !direct.isEmpty {
            self.thumb = direct + "=w600"
            self.thumbFallback = oci.isEmpty ? src : (oci + "?w=600")
            self.regular = direct + "=w2048"
            self.regularFallback = oci.isEmpty ? src : (oci + "?w=2048")
            self.full = direct + "=d"
            self.fullFallback = oci.isEmpty ? src : oci
        } else if !oci.isEmpty {
            self.thumb = oci + "?w=600"
            self.thumbFallback = src
            self.regular = oci + "?w=2048"
            self.regularFallback = src
            self.full = oci
            self.fullFallback = src
        } else {
            let enc = GalleryIOSClient.encodeQueryComponent(src)
            self.thumb = "/api/gallery/static-thumb?src=\(enc)&w=600"
            self.thumbFallback = src
            self.regular = src
            self.regularFallback = ""
            self.full = src
            self.fullFallback = ""
        }
        self.pageThumbs = []
        self.pageSrcs = []
        self.pageRegs = []
        self.pageFulls = []
        let tag = (d["tag"] as? String) ?? ""
        self.tags = tag.isEmpty ? [] : [GalleryIOSTagItem(name: tag, translated: "")]
        self.link = ""
        self.isAI = false
        self.isSensitive = false
        self.isFaved = false
        self.type = "wall"
        self.ugoira = ""
        self.mineKind = "wall"
        self.localKey = wid
        self.atelierImageID = nil
        self.themeID = (d["theme_id"] as? String) ?? "scenery"
        self.themeLabel = (d["theme_label"] as? String) ?? "壁纸"
        self.locationNote = (d["loc"] as? String) ?? ""
        self.stableKey = "wall:\(wid)"
        let fullName = (d["full_name"] as? String) ?? ""
        self.searchBlob = [self.title, fullName, wid, self.themeLabel, self.author, self.locationNote, tag, self.caption]
            .filter { !$0.isEmpty }.joined(separator: " ").lowercased()
    }

    init?(atelier d: [String: Any]) {
        guard let aid = (d["id"] as? NSNumber)?.intValue else { return nil }
        let direct = Self.nonEmpty(d["direct_base_url"]) ?? ""
        let url = Self.nonEmpty(d["url"]) ?? ""
        let thumbUrl = Self.nonEmpty(d["thumb_url"]) ?? ""
        guard !direct.isEmpty || !url.isEmpty || !thumbUrl.isEmpty else { return nil }

        let rawAuthor = (d["author"] as? String) ?? ""
        let isSongArt = (rawAuthor == "song_art") || ((d["scope"] as? String) == "song_art")
        let ociThumb = thumbUrl.isEmpty ? url : thumbUrl
        let ociFull = url.isEmpty ? thumbUrl : url

        self.source = "mine"
        self.rawID = "atelier:\(aid)"
        self.title = Self.nonEmpty(d["title"]) ?? Self.nonEmpty(d["prompt"]) ?? (isSongArt ? "曲绘 #\(aid)" : "画作 #\(aid)")
        if rawAuthor == "nijika" {
            self.author = "虹夏"
        } else if isSongArt {
            self.author = "曲绘"
        } else {
            self.author = rawAuthor
        }
        self.authorID = ""
        self.authorAvatar = ""
        self.authorFollowed = false
        self.createDate = ""
        self.caption = (d["prompt"] as? String) ?? ""
        self.width = CGFloat((d["width"] as? NSNumber)?.doubleValue ?? 0)
        self.height = CGFloat((d["height"] as? NSNumber)?.doubleValue ?? 0)
        self.defaultAspectRatio = 1.33
        if !direct.isEmpty {
            self.thumb = direct + "=w600"
            self.thumbFallback = ociThumb
            self.regular = direct + "=w2048"
            self.regularFallback = ociFull
            self.full = direct + "=d"
            self.fullFallback = ociFull
        } else {
            self.thumb = ociThumb
            self.thumbFallback = (ociThumb != ociFull) ? ociFull : ""
            self.regular = ociFull
            self.regularFallback = ""
            self.full = ociFull
            self.fullFallback = ""
        }
        self.pageThumbs = []
        self.pageSrcs = []
        self.pageRegs = []
        self.pageFulls = []
        self.tags = []
        self.link = ""
        self.isAI = true
        self.isSensitive = false
        self.isFaved = (d["starred"] as? Bool) ?? false
        self.type = "atelier"
        self.ugoira = ""
        self.mineKind = "atelier"
        self.localKey = String(aid)
        self.atelierImageID = aid
        self.themeID = ""
        self.themeLabel = isSongArt ? "曲绘" : "画作"
        self.locationNote = ""
        self.stableKey = "atelier:\(aid)"
        self.searchBlob = [self.title, self.author, self.themeLabel, self.caption]
            .filter { !$0.isEmpty }.joined(separator: " ").lowercased()
    }
}

struct GalleryIOSWallTheme: Identifiable, Equatable, Sendable {
    let id: String
    let label: String
}

/// 零 WebKit 壁纸目录解析器（与 Mac 独立端、Web 端共用同一真源 os-skin.js + wallpaper-data.js）。
enum GalleryIOSWallCatalog {
    static func loadBundled(bundle: Bundle = .main) -> (themes: [GalleryIOSWallTheme], walls: [[String: Any]])? {
        guard let skinURL = bundle.url(forResource: "os-skin", withExtension: "js"),
              let dataURL = bundle.url(forResource: "wallpaper-data", withExtension: "js"),
              let skinJS = try? String(contentsOf: skinURL, encoding: .utf8),
              let dataJS = try? String(contentsOf: dataURL, encoding: .utf8) else {
            return nil
        }
        return evaluate(skinJS: skinJS, wallpaperDataJS: dataJS)
    }

    static func evaluate(skinJS: String, wallpaperDataJS: String) -> (themes: [GalleryIOSWallTheme], walls: [[String: Any]])? {
        let cleanedSkin = stripModuleSyntax(skinJS)
        let cleanedData = stripModuleSyntax(wallpaperDataJS)
        let script = """
        (function() {
          \(cleanedSkin)
          \(cleanedData)
          const shortWallName = (w) => String((w && w.name) || '')
            .replace(/^(?:二十四節気|一日の光|四季の記憶|薄明かりの少女|記憶の風景|夕末×Rella实景|いる風景)\\s+/, '')
            .replace(/^(?:へちま|xilmo@夕末|夕末|Rella|mignon)(?:风|×实景)?\\s*·\\s*/, '')
            .replace(/^[^\\[]*\\[([^\\]]+)\\].*$/, '$1')
            .replace(/\\s*·\\s*\\[.*$/, '')
            .slice(0, 24);
          const themes = (typeof WALL_THEMES !== 'undefined' && Array.isArray(WALL_THEMES) ? WALL_THEMES : [])
            .map((t) => ({ id: String(t.id), label: String(t.label) }));
          const themeLabels = {};
          for (const t of themes) { themeLabels[t.id] = t.label; }
          const rawList = (typeof getAllWallpapers === 'function' ? getAllWallpapers() : []);
          const walls = rawList.filter((w) => w && w.src).map((w) => {
            const tid = (typeof themeOfWallpaper === 'function') ? String(themeOfWallpaper(w)) : 'scenery';
            return {
              id: String(w.id || ''),
              src: String(w.src || ''),
              name: shortWallName(w),
              full_name: String(w.name || ''),
              theme_id: tid,
              theme_label: themeLabels[tid] || '壁纸',
              cast: String(w.cast || ''),
              loc: String(w.loc || ''),
              tag: String(w.tag || ''),
              note: String(w.note || ''),
              portrait: Boolean(w.orient === 'portrait' || w.mcat === 'numazu_vert'),
            };
          });
          return JSON.stringify({ themes, walls });
        })();
        """
        guard let ctx = JSContext(),
              let jsonStr = ctx.evaluateScript(script)?.toString(),
              let data = jsonStr.data(using: .utf8),
              let dict = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
            return nil
        }
        let themes = (dict["themes"] as? [[String: Any]] ?? []).compactMap { t -> GalleryIOSWallTheme? in
            guard let id = t["id"] as? String, !id.isEmpty,
                  let label = t["label"] as? String, !label.isEmpty else { return nil }
            return GalleryIOSWallTheme(id: id, label: label)
        }
        let walls = dict["walls"] as? [[String: Any]] ?? []
        guard !walls.isEmpty else { return nil }
        return (themes, walls)
    }

    private static func stripModuleSyntax(_ source: String) -> String {
        var result: [String] = []
        var skippingMultiline = false
        for line in source.components(separatedBy: .newlines) {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if skippingMultiline {
                if trimmed.contains(";") || trimmed.hasSuffix("}") { skippingMultiline = false }
                continue
            }
            if trimmed.hasPrefix("import ") {
                if !trimmed.contains(";") && !trimmed.contains(" from ") { skippingMultiline = true }
                continue
            }
            if trimmed.hasPrefix("export default ") { continue }
            if trimmed.hasPrefix("export {") {
                if !trimmed.contains("}") { skippingMultiline = true }
                continue
            }
            if trimmed.hasPrefix("export const ") {
                result.append(line.replacingOccurrences(of: "export const ", with: "const "))
            } else if trimmed.hasPrefix("export function ") {
                result.append(line.replacingOccurrences(of: "export function ", with: "function "))
            } else if trimmed.hasPrefix("export let ") {
                result.append(line.replacingOccurrences(of: "export let ", with: "let "))
            } else {
                result.append(line)
            }
        }
        return result.joined(separator: "\n")
    }
}

// MARK: - 漫画模型（对应 /api/books/manga/*）

struct GalleryIOSMangaChapter: Codable, Identifiable, Equatable, Sendable {
    let id: Int
    let title: String
    let locked: Bool

    init(id: Int, title: String, locked: Bool = false) {
        self.id = id
        self.title = title
        self.locked = locked
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(Int.self, forKey: .id)
        title = (try? c.decode(String.self, forKey: .title)) ?? "第\(id)话"
        locked = (try? c.decode(Bool.self, forKey: .locked)) ?? false
    }
}

struct GalleryIOSMangaProgress: Codable, Equatable, Sendable {
    let chapter: GalleryIOSMangaChapter
    let page: Int
    let count: Int
    let at: Int64?

    var displayText: String {
        "\(chapter.title) · \(page + 1)/\(max(1, count)) 页"
    }
}

struct GalleryIOSMangaBookInfo: Equatable, Sendable {
    let description: String
    let authors: [String]
    let status: String
    let tags: [String]

    var subtitleText: String {
        var parts: [String] = []
        if !authors.isEmpty { parts.append(authors.joined(separator: " / ")) }
        if !status.isEmpty { parts.append(status) }
        return parts.joined(separator: " · ")
    }

    init(dict d: [String: Any]) {
        self.description = ((d["description"] as? String) ?? (d["summary"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if let list = d["authors"] as? [String] {
            self.authors = list.filter { !$0.isEmpty }
        } else if let author = d["author"] as? String, !author.isEmpty {
            self.authors = [author]
        } else {
            self.authors = []
        }
        self.status = (d["status"] as? String) ?? ""
        self.tags = (d["tags"] as? [String]) ?? []
    }
}

struct GalleryIOSMangaBook: Codable, Identifiable, Equatable, Sendable {
    let id: Int
    let title: String
    let lang: String
    var pinned: Bool
    var progress: GalleryIOSMangaProgress?

    init(id: Int, title: String, lang: String = "copy", pinned: Bool = false, progress: GalleryIOSMangaProgress? = nil) {
        self.id = id
        self.title = title
        self.lang = lang
        self.pinned = pinned
        self.progress = progress
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(Int.self, forKey: .id)
        title = (try? c.decode(String.self, forKey: .title)) ?? "未命名漫画"
        lang = (try? c.decode(String.self, forKey: .lang)) ?? "copy"
        pinned = (try? c.decode(Bool.self, forKey: .pinned)) ?? false
        progress = try? c.decode(GalleryIOSMangaProgress.self, forKey: .progress)
    }

    var sourceLabel: String {
        switch lang {
        case "zh": return "条漫中文"
        case "ja": return "日漫原版"
        default: return "拷贝漫画"
        }
    }
}
