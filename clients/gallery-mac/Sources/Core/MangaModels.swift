import Foundation

/// 漫画图源（与后端 hakoniwa/books_manga.py 的 SOURCES 键一一对应）
enum MangaSource: String, CaseIterable, Codable, Equatable, Sendable {
    case copy
    case zh
    case ja

    var displayName: String {
        switch self {
        case .copy: return "拷贝漫画"
        case .zh: return "哔哩哔哩漫画"
        case .ja: return "カドコミ"
        }
    }

    static func displayName(for raw: String) -> String {
        MangaSource(rawValue: raw)?.displayName ?? raw
    }
}

/// 章节最小引用（用于 progress 与 mark）
struct MangaChapterRef: Codable, Equatable, Hashable, Sendable {
    var id: Int
    var title: String
}

/// 漫画章节条目（对应 GET /api/books/manga/{book}/chapters）
struct MangaChapter: Codable, Equatable, Hashable, Sendable {
    var id: Int
    var title: String
    var locked: Bool

    init(id: Int, title: String, locked: Bool = false) {
        self.id = id
        self.title = title
        self.locked = locked
    }

    private enum CodingKeys: String, CodingKey {
        case id, title, locked
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(Int.self, forKey: .id)
        title = try c.decode(String.self, forKey: .title)
        locked = try c.decodeIfPresent(Bool.self, forKey: .locked) ?? false
    }

    var ref: MangaChapterRef { MangaChapterRef(id: id, title: title) }

    /// 去掉分组前缀后的精简展示标题（对齐 shelf.js）
    var shortTitle: String {
        let prefixes = ["单行本：", "单行本:", "單行本：", "單行本:", "其他系列：", "其他系列:"]
        for p in prefixes where title.hasPrefix(p) {
            return String(title.dropFirst(p.count)).trimmingCharacters(in: .whitespaces)
        }
        return title
    }
}

/// 阅读位置 / 书签（与后端 books_manga.py 的 pos 契约一致，page 为 0-based）
struct MangaPosition: Codable, Equatable, Hashable, Sendable {
    var chapter: MangaChapterRef
    var page: Int
    var count: Int
    var at: Int64

    var percent: Int {
        guard count > 0 else { return 0 }
        return min(100, max(0, Int(round(Double(page + 1) * 100.0 / Double(count)))))
    }

    var displayText: String {
        if count > 0 {
            return "\(chapter.title) · \(page + 1) / \(count) 页"
        }
        return "\(chapter.title) · 第 \(page + 1) 页"
    }
}

/// 书架作品精简摘要（写入离线 manifest）
struct MangaBookSummary: Codable, Equatable, Hashable, Sendable {
    var id: Int
    var title: String
    var lang: String
}

/// 书架作品条目（对应 GET /api/books/manga/shelf 的 items 元素）
struct MangaBook: Codable, Equatable, Sendable {
    var id: Int
    var title: String
    var lang: String
    var pinned: Bool
    var addedAt: Int64?
    var progress: MangaPosition?
    var positions: [String: [Int]]
    var marks: [String: MangaPosition]

    init(
        id: Int,
        title: String,
        lang: String,
        pinned: Bool = false,
        addedAt: Int64? = nil,
        progress: MangaPosition? = nil,
        positions: [String: [Int]] = [:],
        marks: [String: MangaPosition] = [:]
    ) {
        self.id = id
        self.title = title
        self.lang = lang
        self.pinned = pinned
        self.addedAt = addedAt
        self.progress = progress
        self.positions = positions
        self.marks = marks
    }

    private enum CodingKeys: String, CodingKey {
        case id, title, lang, pinned, addedAt, progress, positions, marks
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(Int.self, forKey: .id)
        title = try c.decode(String.self, forKey: .title)
        lang = try c.decodeIfPresent(String.self, forKey: .lang) ?? MangaSource.copy.rawValue
        pinned = try c.decodeIfPresent(Bool.self, forKey: .pinned) ?? false
        addedAt = try c.decodeIfPresent(Int64.self, forKey: .addedAt)
        progress = try c.decodeIfPresent(MangaPosition.self, forKey: .progress)
        positions = try c.decodeIfPresent([String: [Int]].self, forKey: .positions) ?? [:]
        marks = try c.decodeIfPresent([String: MangaPosition].self, forKey: .marks) ?? [:]
    }

    var summary: MangaBookSummary {
        MangaBookSummary(id: id, title: title, lang: lang)
    }

    var sourceLabel: String {
        MangaSource.displayName(for: lang)
    }

    func chapterPosition(_ chapterID: Int) -> (page: Int, count: Int)? {
        guard let arr = positions[String(chapterID)], arr.count >= 2 else { return nil }
        return (arr[0], arr[1])
    }

    mutating func setChapterPosition(_ chapterID: Int, page: Int, count: Int) {
        positions[String(chapterID)] = [page, count]
    }

    func hasMark(chapterID: Int, page: Int) -> Bool {
        marks["\(chapterID)-\(page)"] != nil
    }

    var sortedMarks: [MangaPosition] {
        marks.values.sorted { $0.at > $1.at }
    }
}

/// 作品简介元信息（对应 GET /api/books/manga/{book}/info）
struct MangaBookInfo: Codable, Equatable, Sendable {
    var author: String?
    var description: String?
    var status: String?

    var statusLabel: String? {
        switch status?.uppercased() {
        case "COMPLETED": return "已完结"
        case "ONGOING": return "连载中"
        default: return nil
        }
    }

    var subtitleText: String {
        [author?.trimmingCharacters(in: .whitespacesAndNewlines), statusLabel]
            .compactMap { $0 }
            .filter { !$0.isEmpty }
            .joined(separator: " · ")
    }
}

/// 发现/搜索列表条目（对应 GET /api/books/manga/catalog/{lang}/{page}）
struct MangaCatalogItem: Codable, Equatable, Sendable {
    var id: Int
    var title: String
}

struct MangaCatalogPage: Codable, Equatable, Sendable {
    var items: [MangaCatalogItem]
    var more: Bool
}

/// 章节分组（对齐 shelf.js 的 chapterGroup）
enum MangaChapterGroup: String, CaseIterable, Equatable, Hashable, Sendable {
    case volume = "单行本"
    case serial = "连载"
    case extra = "番外"

    var unit: String {
        self == .volume ? "卷" : "话"
    }

    static func classify(_ chapter: MangaChapter) -> MangaChapterGroup {
        let t = chapter.title
        if t.range(of: "^(其他系列|番外|特典)|附[錄录]|附[圖图]|特典", options: .regularExpression) != nil {
            return .extra
        }
        if t.range(of: "单行本|單行本|第?\\d+\\s*卷", options: .regularExpression) != nil {
            return .volume
        }
        return .serial
    }
}

/// 原生漫画阅读版式（复用 ReaderStrip 的竖向连续 / 横向连续 / 一页一屏）
enum MangaReaderLayout: String, CaseIterable, Codable, Equatable, Sendable {
    case verticalStrip = "scroll"
    case horizontalStrip = "hlist"
    case fitPage = "page"

    var displayName: String {
        switch self {
        case .verticalStrip: return "连续纵向"
        case .horizontalStrip: return "连续横向"
        case .fitPage: return "一页一屏"
        }
    }

    /// 转换为 ReaderStrip 使用的 GalleryPrefs
    func makeReaderPrefs() -> GalleryPrefs {
        var prefs = GalleryPrefs()
        switch self {
        case .verticalStrip:
            prefs.readerMode = "scroll"
            prefs.readerGap = "small"
            prefs.readerFit = "width"
            prefs.readerWidth = "92"
        case .horizontalStrip:
            prefs.readerMode = "hlist"
            prefs.readerGap = "small"
            prefs.readerFit = "height"
            prefs.readerWidth = "100"
        case .fitPage:
            prefs.readerMode = "scroll"
            prefs.readerGap = "none"
            prefs.readerFit = "height"
            prefs.readerWidth = "100"
        }
        return prefs
    }
}

/// 每本书独立的阅读偏好（持久化到 UserDefaults）
struct MangaReaderSettings: Codable, Equatable, Sendable {
    var layout: MangaReaderLayout
    var rtl: Bool
    var brightness: Double

    static func defaultSettings(for book: MangaBookSummary) -> MangaReaderSettings {
        let isWebtoon = book.title.contains("条漫") || book.title.contains("タテスク")
        let defaultRTL = (book.lang == MangaSource.ja.rawValue || book.lang == MangaSource.copy.rawValue)
        return MangaReaderSettings(
            layout: isWebtoon ? .verticalStrip : .horizontalStrip,
            rtl: defaultRTL,
            brightness: 1.0
        )
    }

    static func load(book: MangaBookSummary, defaults: UserDefaults = .standard) -> MangaReaderSettings {
        let key = "hk.gallery.manga.reader.\(book.id)"
        guard let data = defaults.data(forKey: key),
              let decoded = try? JSONDecoder().decode(MangaReaderSettings.self, from: data) else {
            return defaultSettings(for: book)
        }
        var out = decoded
        if !out.brightness.isFinite { out.brightness = 1.0 }
        out.brightness = min(1.0, max(0.45, out.brightness))
        return out
    }

    func save(bookID: Int, defaults: UserDefaults = .standard) {
        let key = "hk.gallery.manga.reader.\(bookID)"
        if let data = try? JSONEncoder().encode(self) {
            defaults.set(data, forKey: key)
        }
    }
}

/// 离线待同步操作（对齐 POST /api/books/manga/shelf/{book}）
struct MangaPendingOp: Codable, Equatable, Sendable {
    enum Action: String, Codable, Equatable, Sendable {
        case read
        case pin
        case mark
    }

    var queueKey: String
    var bookID: Int
    var title: String
    var lang: String
    var action: Action
    var enabled: Bool?
    var position: MangaPosition?

    static func read(book: MangaBookSummary, position: MangaPosition) -> MangaPendingOp {
        MangaPendingOp(
            queueKey: "\(book.id)/read",
            bookID: book.id,
            title: book.title,
            lang: book.lang,
            action: .read,
            enabled: nil,
            position: position
        )
    }

    static func pin(book: MangaBookSummary, enabled: Bool) -> MangaPendingOp {
        MangaPendingOp(
            queueKey: "\(book.id)/pin",
            bookID: book.id,
            title: book.title,
            lang: book.lang,
            action: .pin,
            enabled: enabled,
            position: nil
        )
    }

    static func mark(book: MangaBookSummary, position: MangaPosition, enabled: Bool) -> MangaPendingOp {
        MangaPendingOp(
            queueKey: "\(book.id)/mark/\(position.chapter.id)/\(position.page)",
            bookID: book.id,
            title: book.title,
            lang: book.lang,
            action: .mark,
            enabled: enabled,
            position: position
        )
    }

    /// 序列化为后端 books_manga.py 接收的 JSON 字典
    func requestBody() -> [String: Any] {
        var body: [String: Any] = [
            "id": bookID,
            "title": title,
            "lang": lang,
            "action": action.rawValue,
        ]
        if let enabled {
            body["enabled"] = enabled
        }
        if let pos = position {
            body["chapter"] = ["id": pos.chapter.id, "title": pos.chapter.title]
            body["page"] = pos.page
            body["count"] = pos.count
            body["at"] = pos.at
        }
        return body
    }
}

/// 书架响应包裹
struct MangaShelfResponse: Codable, Equatable, Sendable {
    var items: [MangaBook]
}

struct MangaChaptersResponse: Codable, Equatable, Sendable {
    var items: [MangaChapter]
}

struct MangaPageCountResponse: Codable, Equatable, Sendable {
    var count: Int
}
