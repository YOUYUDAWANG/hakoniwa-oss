import Foundation

// 阅读（Books）的数据契约，与服务端 hakoniwa/books_http.py · books.py 对齐。
// 解码统一走 LifeJSON（snake_case → camelCase），缺字段一律给默认值，不让一本坏书拖垮整个书架。

/// 书目上附带的阅读摘要（`GET /api/books/library` 每本的 `reading`）。
struct BookReadingSummary: Codable, Hashable {
    var cfi: String = ""
    var fraction: Double = 0
    var chapterTitle: String = ""
    var lastReadAt: String?
    var totalSeconds: Int = 0
    var highlightsCount: Int = 0

    mutating func applyPosition(_ p: PendingBookProgress) {
        guard !p.cfi.isEmpty || p.chapterIndex != nil else { return }
        if !BookReadingState.keepsPage(cfi, incoming: p.cfi, chapter: p.chapterIndex) {
            cfi = p.cfi
            fraction = p.fraction
            chapterTitle = p.chapterTitle
        }
        lastReadAt = ISO8601DateFormatter().string(from: p.updatedAt)
    }

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        cfi = (try? c.decodeIfPresent(String.self, forKey: .cfi)) ?? ""
        fraction = (try? c.decodeIfPresent(Double.self, forKey: .fraction)) ?? 0
        chapterTitle = (try? c.decodeIfPresent(String.self, forKey: .chapterTitle)) ?? ""
        lastReadAt = try? c.decodeIfPresent(String.self, forKey: .lastReadAt)
        totalSeconds = (try? c.decodeIfPresent(Int.self, forKey: .totalSeconds)) ?? 0
        highlightsCount = (try? c.decodeIfPresent(Int.self, forKey: .highlightsCount)) ?? 0
    }
}

/// 书库里的一本书。
struct LibraryBook: Codable, Identifiable, Hashable {
    var id: Int
    var title: String = ""
    var authors: String = ""
    var fileExtension: String = "epub"
    var year: String = ""
    var language: String = ""
    var fileName: String = ""
    var fileSize: Int = 0
    var fileExists: Bool = false
    var downloadUrl: String = ""
    var coverUrl: String = ""
    var readable: Bool = false
    var wereadStatus: String = "none"
    var wereadError: String = ""
    var createdAt: String?
    var reading: BookReadingSummary = BookReadingSummary()
    var readingStatus: String = "reading"
    struct Series: Codable, Hashable {
        let key, title: String
        let volume: Int
        var label: String? = nil

        init(key: String, title: String, volume: Int, label: String? = nil) {
            self.key = key
            self.title = title
            self.volume = volume
            self.label = label
        }

        var sortKey: Double {
            if let l = label, let d = Double(l) { return d }
            return Double(volume)
        }

        var displayLabel: String {
            if let l = label, !l.isEmpty {
                let isNumeric = l.range(of: #"^\d+(?:\.\d+)?$"#, options: .regularExpression) != nil
                return isNumeric ? "第 \(l) 卷" : l
            }
            return "第 \(volume) 卷"
        }
    }
    var series: Series?
    var shelfTags: [String] = []
    var coverUpdatedAt: String?

    enum CodingKeys: String, CodingKey {
        case id, title, authors, year, language, fileName, fileSize, fileExists, downloadUrl, coverUrl
        case readable, wereadStatus, wereadError, createdAt, reading
        case readingStatus, shelfTags, coverUpdatedAt, series
        case fileExtension = "extension"
    }

    init(id: Int, title: String, authors: String = "", fileExtension: String = "epub", readable: Bool = true) {
        self.id = id
        self.title = title
        self.authors = authors
        self.fileExtension = fileExtension
        self.readable = readable
        self.fileExists = true
        self.downloadUrl = "/api/books/\(id)/file"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(Int.self, forKey: .id)
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        authors = (try? c.decodeIfPresent(String.self, forKey: .authors)) ?? ""
        fileExtension = ((try? c.decodeIfPresent(String.self, forKey: .fileExtension)) ?? "").lowercased()
        year = (try? c.decodeIfPresent(String.self, forKey: .year)) ?? ""
        language = (try? c.decodeIfPresent(String.self, forKey: .language)) ?? ""
        fileName = (try? c.decodeIfPresent(String.self, forKey: .fileName)) ?? ""
        fileSize = (try? c.decodeIfPresent(Int.self, forKey: .fileSize)) ?? 0
        fileExists = (try? c.decodeIfPresent(Bool.self, forKey: .fileExists)) ?? false
        downloadUrl = (try? c.decodeIfPresent(String.self, forKey: .downloadUrl)) ?? ""
        coverUrl = (try? c.decodeIfPresent(String.self, forKey: .coverUrl)) ?? ""
        readable = (try? c.decodeIfPresent(Bool.self, forKey: .readable)) ?? false
        wereadStatus = (try? c.decodeIfPresent(String.self, forKey: .wereadStatus)) ?? "none"
        wereadError = (try? c.decodeIfPresent(String.self, forKey: .wereadError)) ?? ""
        createdAt = try? c.decodeIfPresent(String.self, forKey: .createdAt)
        reading = (try? c.decodeIfPresent(BookReadingSummary.self, forKey: .reading)) ?? BookReadingSummary()
        let rawStatus = ((try? c.decodeIfPresent(String.self, forKey: .readingStatus)) ?? "").lowercased()
        readingStatus = ["reading", "finished", "want"].contains(rawStatus) ? rawStatus : "reading"
        series = try? c.decodeIfPresent(Series.self, forKey: .series)
        shelfTags = (try? c.decodeIfPresent([String].self, forKey: .shelfTags)) ?? []
        coverUpdatedAt = try? c.decodeIfPresent(String.self, forKey: .coverUpdatedAt)
    }

    var displayTitle: String { title.isEmpty ? "未命名 #\(id)" : title }
    /// 本机文件扩展名（只留字母数字，空的按 epub）。
    var localExt: String { BookLocalStore.sanitizedExt(fileExtension) }
    /// TXT 通过服务端无损虚拟 EPUB 直读，其余维持原扩展名。
    var readerExt: String { localExt == "txt" ? "epub" : localExt }
    /// PDF 由 PDFKit 原生打开，本地 CBZ 与在线漫画走原生图片漫画阅读器，其余走 foliate-js。
    /// 注意：本机导入的临时离线图书也使用负 ID，不能仅凭 `id < 0` 误判为漫画。
    var isPDFFile: Bool { localExt == "pdf" }
    var isOnlineManga: Bool { id < 0 && localExt == "manga" }
    /// 仅本机导入、尚未同步到箱庭书库的临时书（负 ID 且非在线漫画）。
    var isLocalOnlyImport: Bool { id < 0 && !isOnlineManga }
    var isComicFile: Bool { localExt == "cbz" || isOnlineManga }
    var openableInReader: Bool { BookLocalStore.readerExts.contains(localExt) }
    var wereadSent: Bool { ["sent", "already_existed"].contains(wereadStatus) }
}

struct BookLibraryEnvelope: Codable {
    var books: [LibraryBook]
    var nextOffset: Int?
}

/// 阅读偏好。键和值与网页阅读器共用。
struct BookPrefs: Codable, Hashable {
    enum Theme: String, CaseIterable, Codable { case auto, paper, sepia, night }
    enum Flow: String, CaseIterable, Codable { case paginated, scrolled }
    enum Face: String, CaseIterable, Codable { case book, mincho, gothic }

    enum Margin: String, CaseIterable, Codable { case narrow, medium, wide }
    enum WritingMode: String, CaseIterable, Codable { case auto, horizontal }
    enum TurnMode: String, CaseIterable, Codable { case book, ltr }
    enum AidMode: String, CaseIterable, Codable { case adaptive, off }
    enum FuriganaMode: String, CaseIterable, Codable { case smart, all, off }
    enum FuriganaStyle: String, CaseIterable, Codable { case blend, subtle }
    enum PageTransition: String, CaseIterable, Codable { case slide, curl, fade }
    enum SpacingScale: String, CaseIterable, Codable { case tight, normal, wide }
    enum TapLookupMode: String, CaseIterable, Codable { case double = "doubleTap", single }

    var theme: Theme = .auto
    var font: Int = 100
    var flow: Flow = .paginated
    var face: Face = .book
    var lineHeight: Double = 1.75
    var margin: Margin = .medium
    var letterSpacing: SpacingScale = .normal
    var paraSpacing: SpacingScale = .normal
    var customFont: String = ""
    var writingMode: WritingMode = .auto
    var turnMode: TurnMode = .book
    var aidMode: AidMode = .adaptive
    var furiganaMode: FuriganaMode = .smart
    var furiganaStyle: FuriganaStyle = .blend
    var pageTransition: PageTransition = .slide
    var keepAwake: Bool = false
    var tapLookup: TapLookupMode = .single
    var ttsModel: String = "s3-pro-free"
    var ttsVoice: String = ""
    var ttsRate: Double = 1.0
    var ttsDualVoice: Bool = false
    var ttsMultiVoice: Bool = true
    var ttsDialogueVoice: String = ""
    var ttsEmotionTags: Bool = true
    var ttsNarration = 2
    var ttsDialogue = 3
    var ttsPauseMs = 120

    static let lineHeights = [1.5, 1.75, 2.0]

    static let fontRange = 75...180
    static let fontStep = 5

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        theme = (try? c.decodeIfPresent(String.self, forKey: .theme)).flatMap(Theme.init(rawValue:)) ?? .auto
        let rawFont = (try? c.decodeIfPresent(Double.self, forKey: .font)) ?? nil
        font = Int(min(max(rawFont ?? 100, Double(Self.fontRange.lowerBound)), Double(Self.fontRange.upperBound)))
        flow = (try? c.decodeIfPresent(String.self, forKey: .flow)).flatMap(Flow.init(rawValue:)) ?? .paginated
        face = (try? c.decodeIfPresent(String.self, forKey: .face)).flatMap(Face.init(rawValue:)) ?? .book
        let rawLineHeight = (try? c.decode(Double.self, forKey: .lineHeight)) ?? 1.75
        lineHeight = Self.lineHeights.contains(rawLineHeight) ? rawLineHeight : 1.75
        margin = (try? c.decode(Margin.self, forKey: .margin)) ?? .medium
        letterSpacing = (try? c.decodeIfPresent(String.self, forKey: .letterSpacing)).flatMap(SpacingScale.init(rawValue:)) ?? .normal
        paraSpacing = (try? c.decodeIfPresent(String.self, forKey: .paraSpacing)).flatMap(SpacingScale.init(rawValue:)) ?? .normal
        customFont = (try? c.decodeIfPresent(String.self, forKey: .customFont)) ?? ""
        writingMode = (try? c.decode(WritingMode.self, forKey: .writingMode)) ?? .auto
        turnMode = (try? c.decode(TurnMode.self, forKey: .turnMode)) ?? .book
        aidMode = (try? c.decodeIfPresent(String.self, forKey: .aidMode)).flatMap(AidMode.init(rawValue:)) ?? .adaptive
        furiganaMode = (try? c.decodeIfPresent(String.self, forKey: .furiganaMode)).flatMap(FuriganaMode.init(rawValue:)) ?? .smart
        furiganaStyle = (try? c.decodeIfPresent(String.self, forKey: .furiganaStyle)).flatMap(FuriganaStyle.init(rawValue:)) ?? .blend
        pageTransition = (try? c.decodeIfPresent(String.self, forKey: .pageTransition)).flatMap(PageTransition.init(rawValue:)) ?? .slide
        keepAwake = (try? c.decodeIfPresent(Bool.self, forKey: .keepAwake)) ?? false
        tapLookup = (try? c.decodeIfPresent(String.self, forKey: .tapLookup)).flatMap(TapLookupMode.init(rawValue:)) ?? .single
        let rawTtsModel = (try? c.decodeIfPresent(String.self, forKey: .ttsModel)) ?? "s3-pro-free"
        ttsModel = ["irodori-v5", "s3-pro-free", "s2.1-pro-free", "edge-neural"].contains(rawTtsModel) ? rawTtsModel : "s3-pro-free"
        ttsVoice = (try? c.decodeIfPresent(String.self, forKey: .ttsVoice)) ?? ""
        let rawRate = (try? c.decodeIfPresent(Double.self, forKey: .ttsRate)) ?? 1.0
        ttsRate = min(max(rawRate, 0.75), 2.0)
        ttsDualVoice = (try? c.decodeIfPresent(Bool.self, forKey: .ttsDualVoice)) ?? false
        ttsMultiVoice = (try? c.decodeIfPresent(Bool.self, forKey: .ttsMultiVoice)) ?? true
        ttsDialogueVoice = (try? c.decodeIfPresent(String.self, forKey: .ttsDialogueVoice)) ?? ""
        ttsNarration = min(3, max(0, (try? c.decode(Int.self, forKey: .ttsNarration)) ?? 2))
        ttsDialogue = min(3, max(0, (try? c.decode(Int.self, forKey: .ttsDialogue)) ?? 3))
        ttsPauseMs = min(600, max(0, (try? c.decode(Int.self, forKey: .ttsPauseMs)) ?? 120))
        ttsEmotionTags = (try? c.decodeIfPresent(Bool.self, forKey: .ttsEmotionTags)) ?? true
    }

    var jsonObject: [String: Any] {
        [
            "theme": theme.rawValue, "font": font, "flow": flow.rawValue, "face": face.rawValue,
            "lineHeight": lineHeight, "margin": margin.rawValue,
            "letterSpacing": letterSpacing.rawValue, "paraSpacing": paraSpacing.rawValue,
            "customFont": customFont,
            "writingMode": writingMode.rawValue, "turnMode": turnMode.rawValue,
            "aidMode": aidMode.rawValue, "furiganaMode": furiganaMode.rawValue,
            "furiganaStyle": furiganaStyle.rawValue, "pageTransition": pageTransition.rawValue,
            "keepAwake": keepAwake, "tapLookup": tapLookup.rawValue,
            "ttsModel": ttsModel, "ttsVoice": ttsVoice, "ttsRate": ttsRate,
            "ttsDualVoice": ttsDualVoice, "ttsMultiVoice": ttsMultiVoice, "ttsDialogueVoice": ttsDialogueVoice,
            "ttsEmotionTags": ttsEmotionTags,
            "ttsNarration": ttsNarration, "ttsDialogue": ttsDialogue, "ttsPauseMs": ttsPauseMs,
        ]
    }
}

/// `GET /api/books/{id}/reading` 里的 state。
struct BookReadingState: Codable, Hashable {
    static func epubSpineIndex(fromCFI raw: String?) -> Int? {
        guard let s = raw?.trimmingCharacters(in: .whitespacesAndNewlines),
              s.hasPrefix("epubcfi(/6/") else { return nil }
        let rest = s.dropFirst("epubcfi(/6/".count)
        let digits = rest.prefix(while: { $0.isNumber })
        guard let step = Int(digits), step >= 2, step % 2 == 0 else { return nil }
        return (step / 2) - 1
    }

    static func readDate(_ text: String?) -> Date {
        guard let text else { return .distantPast }
        return (try? Date.ISO8601FormatStyle(includingFractionalSeconds: true).parse(text))
            ?? (try? Date.ISO8601FormatStyle().parse(text)) ?? .distantPast
    }

    var hasPosition: Bool {
        !cfi.isEmpty || fraction > 0 || (currentChapterIndex ?? 0) > 0
    }

    // 后台听书只知道章节，不能把同章读到一半的精确页退到章首。
    static func keepsPage(_ cfi: String, incoming: String, chapter: Int?) -> Bool {
        guard let current = epubSpineIndex(fromCFI: cfi), cfi.contains("!/"),
              current == (epubSpineIndex(fromCFI: incoming) ?? chapter) else { return false }
        return incoming.isEmpty || (epubSpineIndex(fromCFI: incoming) != nil && !incoming.contains("!/"))
    }

    mutating func mergeShelfPosition(_ summary: BookReadingSummary) {
        guard !summary.cfi.isEmpty || summary.fraction > 0 else { return }
        guard !hasPosition || Self.readDate(summary.lastReadAt) > Self.readDate(lastReadAt) else { return }
        if summary.cfi.isEmpty && !cfi.isEmpty { return }
        guard !Self.keepsPage(cfi, incoming: summary.cfi, chapter: nil) else { return }
        cfi = summary.cfi
        fraction = summary.fraction
        currentChapterIndex = Self.epubSpineIndex(fromCFI: cfi)
        chapterTitle = summary.chapterTitle
        lastReadAt = summary.lastReadAt
    }

    mutating func apply(_ progress: PendingBookProgress) {
        if let value = progress.prefs { prefs = value }
        if Self.keepsPage(cfi, incoming: progress.cfi, chapter: progress.chapterIndex) {
            lastReadAt = ISO8601DateFormatter().string(from: progress.updatedAt)
            return
        }
        if !progress.cfi.isEmpty {
            cfi = progress.cfi
            fraction = progress.fraction
            chapterTitle = progress.chapterTitle
            if let ch = progress.chapterIndex ?? Self.epubSpineIndex(fromCFI: progress.cfi) {
                currentChapterIndex = ch
            }
            lastReadAt = ISO8601DateFormatter().string(from: progress.updatedAt)
        } else if let ch = progress.chapterIndex {
            // 后台听书跨章不生成 WebKit CFI，主动清空旧章 CFI 避免重开触发假「跨端阅读冲突」，并记下目标章节号
            cfi = ""
            currentChapterIndex = ch
            if progress.fraction > 0 { fraction = progress.fraction }
            if !progress.chapterTitle.isEmpty { chapterTitle = progress.chapterTitle }
            lastReadAt = ISO8601DateFormatter().string(from: progress.updatedAt)
        }
    }

    var cfi: String = ""
    var fraction: Double = 0
    var chapterTitle: String = ""
    var currentChapterIndex: Int? = nil
    var lastReadAt: String?
    var totalSeconds: Int = 0
    var prefs: BookPrefs = BookPrefs()
    var updatedAt: String?

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        cfi = (try? c.decodeIfPresent(String.self, forKey: .cfi)) ?? ""
        fraction = (try? c.decodeIfPresent(Double.self, forKey: .fraction)) ?? 0
        chapterTitle = (try? c.decodeIfPresent(String.self, forKey: .chapterTitle)) ?? ""
        currentChapterIndex = try? c.decodeIfPresent(Int.self, forKey: .currentChapterIndex)
        lastReadAt = try? c.decodeIfPresent(String.self, forKey: .lastReadAt)
        totalSeconds = (try? c.decodeIfPresent(Int.self, forKey: .totalSeconds)) ?? 0
        prefs = (try? c.decodeIfPresent(BookPrefs.self, forKey: .prefs)) ?? BookPrefs()
        updatedAt = try? c.decodeIfPresent(String.self, forKey: .updatedAt)
    }
}

/// 一条划线（和想法）。
struct BookHighlight: Codable, Identifiable, Hashable {
    var id: Int
    var bookId: Int = 0
    var cfi: String = ""
    var quote: String = ""
    var note: String = ""
    var chapterTitle: String = ""
    var color: String = "amber"
    var createdAt: String?
    var updatedAt: String?

    static let colors = ["amber", "rose", "mint", "sky", "violet"]

    /// 统一双端划线色板，同时向后兼容早期 PDF 记录中的 `blue` / `green` / `pink` 旧色值。
    static func normalizedColor(_ raw: String) -> String {
        switch raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "rose", "pink": return "rose"
        case "mint", "green": return "mint"
        case "sky", "blue": return "sky"
        case "violet", "purple": return "violet"
        default: return "amber"
        }
    }

    init(id: Int, cfi: String, quote: String, note: String = "", chapterTitle: String = "", color: String = "amber") {
        self.id = id
        self.cfi = cfi
        self.quote = quote
        self.note = note
        self.chapterTitle = chapterTitle
        self.color = color
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(Int.self, forKey: .id)
        bookId = (try? c.decodeIfPresent(Int.self, forKey: .bookId)) ?? 0
        cfi = (try? c.decodeIfPresent(String.self, forKey: .cfi)) ?? ""
        quote = (try? c.decodeIfPresent(String.self, forKey: .quote)) ?? ""
        note = (try? c.decodeIfPresent(String.self, forKey: .note)) ?? ""
        chapterTitle = (try? c.decodeIfPresent(String.self, forKey: .chapterTitle)) ?? ""
        color = (try? c.decodeIfPresent(String.self, forKey: .color)) ?? "amber"
        createdAt = try? c.decodeIfPresent(String.self, forKey: .createdAt)
        updatedAt = try? c.decodeIfPresent(String.self, forKey: .updatedAt)
    }

    var jsonObject: [String: Any] { ["id": id, "cfi": cfi, "color": color] }
}

struct BookBookmark: Codable, Identifiable, Hashable {
    var id: Int
    var cfi: String
    var fraction: Double
    var chapterTitle: String
    var excerpt: String
    var createdAt: String?
}

struct BookBookmarkEnvelope: Decodable {
    var bookmark: BookBookmark
}

struct BookUploadEnvelope: Decodable {
    var book: LibraryBook
    var reused: Bool
}

struct BookDeleteEnvelope: Decodable {
    var id: Int
    var removedFile: Bool
}

struct BookReadingEnvelope: Codable {
    var book: LibraryBook?
    var state: BookReadingState
    var highlights: [BookHighlight]
    var bookmarks: [BookBookmark]
    var nextVolume: LibraryBook? = nil

    enum CodingKeys: String, CodingKey {
        case book, state, highlights, bookmarks
        case nextVolume = "next_volume"
    }

    init(
        book: LibraryBook?,
        state: BookReadingState,
        highlights: [BookHighlight],
        bookmarks: [BookBookmark] = [],
        nextVolume: LibraryBook? = nil
    ) {
        self.book = book
        self.state = state
        self.highlights = highlights
        self.bookmarks = bookmarks
        self.nextVolume = nextVolume
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        book = try? c.decodeIfPresent(LibraryBook.self, forKey: .book)
        state = (try? c.decodeIfPresent(BookReadingState.self, forKey: .state)) ?? BookReadingState()
        highlights = (try? c.decodeIfPresent([BookHighlight].self, forKey: .highlights)) ?? []
        bookmarks = (try? c.decodeIfPresent([BookBookmark].self, forKey: .bookmarks)) ?? []
        nextVolume = try? c.decodeIfPresent(LibraryBook.self, forKey: .nextVolume)
    }
}

struct BookHighlightEnvelope: Decodable {
    var highlight: BookHighlight
}

// MARK: - Z-Library 搜书

struct BookSearchItem: Decodable, Identifiable, Hashable {
    var ref: String
    var title: String = ""
    var authorsText: String = ""
    var fileExtension: String = ""
    var size: String = ""
    var year: String = ""
    var language: String = ""
    var publisher: String = ""
    var cover: String = ""

    var id: String { ref }

    enum CodingKeys: String, CodingKey {
        case ref, title, authorsText, size, year, language, publisher, cover
        case fileExtension = "extension"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ref = (try? c.decodeIfPresent(String.self, forKey: .ref)) ?? ""
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        authorsText = (try? c.decodeIfPresent(String.self, forKey: .authorsText)) ?? ""
        fileExtension = ((try? c.decodeIfPresent(String.self, forKey: .fileExtension)) ?? "").lowercased()
        size = (try? c.decodeIfPresent(String.self, forKey: .size)) ?? ""
        year = (try? c.decodeIfPresent(String.self, forKey: .year)) ?? ""
        language = (try? c.decodeIfPresent(String.self, forKey: .language)) ?? ""
        publisher = (try? c.decodeIfPresent(String.self, forKey: .publisher)) ?? ""
        cover = (try? c.decodeIfPresent(String.self, forKey: .cover)) ?? ""
    }
}

struct BookSearchEnvelope: Decodable {
    var books: [BookSearchItem]
}

struct BookDownloadEnvelope: Decodable {
    var book: LibraryBook
    var warning: String?
}

// MARK: - 离线进度队列

/// 还没报上去的本机进度：最新位置覆盖旧位置，阅读秒数累加。
struct PendingBookProgress: Codable, Equatable {
    var bookId: Int
    var cfi: String
    var fraction: Double
    var chapterTitle: String
    var chapterIndex: Int? = nil
    var pendingSeconds: Double
    var prefs: BookPrefs?
    var updatedAt: Date
    /// 上传阅读偏好的设备端标识；iOS 旧队列缺省仍是 ios，Mac 明确写 mac。
    var client: String = "ios"
    /// 本机修改位置前最后一次与服务端确认的 CFI；用于短间隔/时钟偏差下识别跨端位置冲突。
    var baseCfi: String? = nil

    /// 服务端单次只认 1…7200 秒（books.SESSION_MAX_REPORT），多的分几次报。
    static let maxReportSeconds = 7200
    /// 服务端按秒计数，一次报不满一秒的零头留在待报里，下次联网接着报。
    static let minReportSeconds = 1

    /// 是否包含需要立即上报的位置或阅读偏好改动（即使本次停留不足一秒也应同步位置/偏好）。
    var hasPositionOrPrefs: Bool { !cfi.isEmpty || chapterIndex != nil || prefs != nil }

    init(
        bookId: Int,
        cfi: String,
        fraction: Double,
        chapterTitle: String,
        chapterIndex: Int? = nil,
        pendingSeconds: Double,
        prefs: BookPrefs?,
        updatedAt: Date,
        client: String = "ios",
        baseCfi: String? = nil
    ) {
        self.bookId = bookId
        self.cfi = cfi
        self.fraction = fraction
        self.chapterTitle = chapterTitle
        self.chapterIndex = chapterIndex
        self.pendingSeconds = pendingSeconds
        self.prefs = prefs
        self.updatedAt = updatedAt
        self.client = client
        self.baseCfi = baseCfi
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        bookId = try c.decode(Int.self, forKey: .bookId)
        cfi = (try? c.decodeIfPresent(String.self, forKey: .cfi)) ?? ""
        fraction = (try? c.decodeIfPresent(Double.self, forKey: .fraction)) ?? 0
        chapterTitle = (try? c.decodeIfPresent(String.self, forKey: .chapterTitle)) ?? ""
        chapterIndex = try? c.decodeIfPresent(Int.self, forKey: .chapterIndex)
        pendingSeconds = (try? c.decodeIfPresent(Double.self, forKey: .pendingSeconds)) ?? 0
        prefs = try? c.decodeIfPresent(BookPrefs.self, forKey: .prefs)
        updatedAt = (try? c.decodeIfPresent(Date.self, forKey: .updatedAt)) ?? Date()
        client = ((try? c.decodeIfPresent(String.self, forKey: .client)) ?? "ios").lowercased()
        baseCfi = try? c.decodeIfPresent(String.self, forKey: .baseCfi)
    }

    mutating func merge(_ newer: PendingBookProgress) {
        // 多次离线翻页合并时保留最早那次服务端已确认的基线位置，避免把中间翻页误当成服务端基线。
        if baseCfi == nil, let incomingBase = newer.baseCfi { baseCfi = incomingBase }
        if let p = newer.prefs { prefs = p }
        pendingSeconds += max(0, newer.pendingSeconds)
        updatedAt = max(updatedAt, newer.updatedAt)
        // 队列里这一条自己的旧位置才是比较基准，不能拿 BookReadingState 的当前页比：
        // 那一条可能已经被更晚的翻页写过，拿它当基准会把这次的新位置判成「同一页」而整个吞掉。
        let stale = cfi
        let staleChapter = chapterIndex
        let movesChapter = newer.cfi.isEmpty && newer.chapterIndex != nil && newer.chapterIndex != staleChapter
        if movesChapter {
            // 换了章：精确 CFI 已经不成立，退到章首，等下次翻页再补上精确位置。
            cfi = ""
            chapterIndex = newer.chapterIndex
            if !newer.chapterTitle.isEmpty { chapterTitle = newer.chapterTitle }
            if newer.fraction > 0 { fraction = newer.fraction }
            return
        }
        guard !BookReadingState.keepsPage(stale, incoming: newer.cfi, chapter: staleChapter) else { return }
        if !newer.cfi.isEmpty {
            cfi = newer.cfi
            fraction = newer.fraction
            chapterTitle = newer.chapterTitle
            if let ch = newer.chapterIndex { chapterIndex = ch }
        } else if let ch = newer.chapterIndex {
            if chapterIndex != ch {
                cfi = ""
                chapterIndex = ch
            }
            if !newer.chapterTitle.isEmpty { chapterTitle = newer.chapterTitle }
            if newer.fraction > 0 { fraction = newer.fraction }
        }
    }

    /// 本次要报的整秒数（不超过服务端上限）。
    var reportableSeconds: Int { min(Int(pendingSeconds.rounded(.down)), Self.maxReportSeconds) }

    func body(seconds: Int, forcePosition: Bool = false) -> [String: Any] {
        // force_position 是用户明确选「留在这台设备」的覆盖写：这一条就是位置真源，
        // 时间戳取现在，否则会被判成旧位置又退回来。
        var stamp = updatedAt
        if forcePosition { stamp = Date() }
        let iso = ISO8601DateFormatter()
        iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        var out: [String: Any] = [
            "cfi": cfi,
            "fraction": min(max(fraction, 0), 1),
            "chapter_title": chapterTitle,
            "session_seconds": seconds,
            "client": client,
            "client_updated_at": iso.string(from: stamp),
        ]
        if forcePosition {
            out["force_position"] = true
        } else if let baseCfi {
            out["base_cfi"] = baseCfi
        }
        if let chapterIndex { out["chapter_index"] = chapterIndex }
        if let prefs { out["prefs"] = prefs.jsonObject }
        return out
    }
}

// MARK: - 跨语言认知增强与防剧透边界契约

struct BookEnhancementCue: Codable, Hashable, Identifiable {
    var id: String = ""
    var kind: String = "misread"
    var pIdx: Int = 0
    var offset: Int = 0
    var surface: String = ""
    var sentence: String = ""
    var patternKey: String = ""
    var l1: String = ""
    var l2: String = ""
    var l3: String = ""
    var l4: String = ""

    init(
        id: String = "",
        kind: String = "misread",
        pIdx: Int = 0,
        offset: Int = 0,
        surface: String = "",
        sentence: String = "",
        patternKey: String = "",
        l1: String = "",
        l2: String = "",
        l3: String = "",
        l4: String = ""
    ) {
        self.id = id
        self.kind = kind
        self.pIdx = pIdx
        self.offset = offset
        self.surface = surface
        self.sentence = sentence
        self.patternKey = patternKey
        self.l1 = l1
        self.l2 = l2
        self.l3 = l3
        self.l4 = l4
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? ""
        kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? "misread"
        pIdx = (try? c.decodeIfPresent(Int.self, forKey: .pIdx)) ?? 0
        offset = (try? c.decodeIfPresent(Int.self, forKey: .offset)) ?? 0
        surface = (try? c.decodeIfPresent(String.self, forKey: .surface)) ?? ""
        sentence = (try? c.decodeIfPresent(String.self, forKey: .sentence)) ?? ""
        patternKey = (try? c.decodeIfPresent(String.self, forKey: .patternKey)) ?? ""
        l1 = (try? c.decodeIfPresent(String.self, forKey: .l1)) ?? ""
        l2 = (try? c.decodeIfPresent(String.self, forKey: .l2)) ?? ""
        l3 = (try? c.decodeIfPresent(String.self, forKey: .l3)) ?? ""
        l4 = (try? c.decodeIfPresent(String.self, forKey: .l4)) ?? ""
    }
}

struct BookEnhancementFurigana: Codable, Hashable {
    var surface: String = ""
    var lemma: String = ""
    var reading: String = ""
    var pIdx: Int = 0
    var offset: Int = 0
    var occurrences: [[Int]] = []
    var meaningKnown: Bool = true

    init(
        surface: String = "",
        lemma: String = "",
        reading: String = "",
        pIdx: Int = 0,
        offset: Int = 0,
        occurrences: [[Int]] = [],
        meaningKnown: Bool = true
    ) {
        self.surface = surface
        self.lemma = lemma
        self.reading = reading
        self.pIdx = pIdx
        self.offset = offset
        self.occurrences = occurrences
        self.meaningKnown = meaningKnown
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        surface = (try? c.decodeIfPresent(String.self, forKey: .surface)) ?? ""
        lemma = (try? c.decodeIfPresent(String.self, forKey: .lemma)) ?? ""
        reading = (try? c.decodeIfPresent(String.self, forKey: .reading)) ?? ""
        pIdx = (try? c.decodeIfPresent(Int.self, forKey: .pIdx)) ?? 0
        offset = (try? c.decodeIfPresent(Int.self, forKey: .offset)) ?? 0
        occurrences = (try? c.decodeIfPresent([[Int]].self, forKey: .occurrences)) ?? []
        meaningKnown = (try? c.decodeIfPresent(Bool.self, forKey: .meaningKnown)) ?? true
    }
}

struct BookLookupEntry: Codable, Hashable {
    /// 浮卡标题行已显示读音时，L1 去掉服务端拼的「读音 · 」前缀，避免同一读音出现两次。
    var l1WithoutReadingPrefix: String {
        guard !reading.isEmpty, reading != surface else { return l1 }
        for sep in [" · ", "·"] where l1.hasPrefix(reading + sep) {
            let rest = l1.dropFirst(reading.count + sep.count).trimmingCharacters(in: .whitespaces)
            if !rest.isEmpty { return rest }
        }
        return l1
    }

    var targetKind: String = "lexicon"
    var targetKey: String = ""
    var lang: String = "ja"
    var surface: String = ""
    var reading: String = ""
    var pos: String = ""
    var jlpt: String = ""
    var senses: [String] = []
    var hintChannel: String = ""
    var meaningState: String = ""
    var readingState: String = ""
    var l1: String = ""
    var l2: String = ""
    var l3: String = ""
    var l4: String = ""
    var userLocked: Bool = false

    init(
        targetKind: String = "lexicon",
        targetKey: String = "",
        lang: String = "ja",
        surface: String = "",
        reading: String = "",
        pos: String = "",
        jlpt: String = "",
        senses: [String] = [],
        hintChannel: String = "",
        meaningState: String = "",
        readingState: String = "",
        l1: String = "",
        l2: String = "",
        l3: String = "",
        l4: String = "",
        userLocked: Bool = false
    ) {
        self.targetKind = targetKind
        self.targetKey = targetKey
        self.lang = lang
        self.surface = surface
        self.reading = reading
        self.pos = pos
        self.jlpt = jlpt
        self.senses = senses
        self.hintChannel = hintChannel
        self.meaningState = meaningState
        self.readingState = readingState
        self.l1 = l1
        self.l2 = l2
        self.l3 = l3
        self.l4 = l4
        self.userLocked = userLocked
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        targetKind = (try? c.decodeIfPresent(String.self, forKey: .targetKind)) ?? "lexicon"
        targetKey = (try? c.decodeIfPresent(String.self, forKey: .targetKey)) ?? ""
        lang = (try? c.decodeIfPresent(String.self, forKey: .lang)) ?? "ja"
        surface = (try? c.decodeIfPresent(String.self, forKey: .surface)) ?? ""
        reading = (try? c.decodeIfPresent(String.self, forKey: .reading)) ?? ""
        pos = (try? c.decodeIfPresent(String.self, forKey: .pos)) ?? ""
        jlpt = (try? c.decodeIfPresent(String.self, forKey: .jlpt)) ?? ""
        senses = (try? c.decodeIfPresent([String].self, forKey: .senses)) ?? []
        hintChannel = (try? c.decodeIfPresent(String.self, forKey: .hintChannel)) ?? ""
        meaningState = (try? c.decodeIfPresent(String.self, forKey: .meaningState)) ?? ""
        readingState = (try? c.decodeIfPresent(String.self, forKey: .readingState)) ?? ""
        l1 = (try? c.decodeIfPresent(String.self, forKey: .l1)) ?? ""
        l2 = (try? c.decodeIfPresent(String.self, forKey: .l2)) ?? ""
        l3 = (try? c.decodeIfPresent(String.self, forKey: .l3)) ?? ""
        l4 = (try? c.decodeIfPresent(String.self, forKey: .l4)) ?? ""
        userLocked = (try? c.decodeIfPresent(Bool.self, forKey: .userLocked)) ?? false
    }
}

struct BookSpoilerBoundary: Codable, Hashable {
    var bookId: Int = 0
    var currentChapter: Int = 0
    var spoilerMode: String = "protect"
    var readingPattern: String = "sequential"
    var allowedChapters: [Int] = []
    var chapterCount: Int = 0
    var fenceActive: Bool = true

    init(
        bookId: Int = 0,
        currentChapter: Int = 0,
        spoilerMode: String = "protect",
        readingPattern: String = "sequential",
        allowedChapters: [Int] = [],
        chapterCount: Int = 0,
        fenceActive: Bool = true
    ) {
        self.bookId = bookId
        self.currentChapter = currentChapter
        self.spoilerMode = spoilerMode
        self.readingPattern = readingPattern
        self.allowedChapters = allowedChapters
        self.chapterCount = chapterCount
        self.fenceActive = fenceActive
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        bookId = (try? c.decodeIfPresent(Int.self, forKey: .bookId)) ?? 0
        currentChapter = (try? c.decodeIfPresent(Int.self, forKey: .currentChapter)) ?? 0
        spoilerMode = (try? c.decodeIfPresent(String.self, forKey: .spoilerMode)) ?? "protect"
        readingPattern = (try? c.decodeIfPresent(String.self, forKey: .readingPattern)) ?? "sequential"
        allowedChapters = (try? c.decodeIfPresent([Int].self, forKey: .allowedChapters)) ?? []
        chapterCount = (try? c.decodeIfPresent(Int.self, forKey: .chapterCount)) ?? 0
        fenceActive = (try? c.decodeIfPresent(Bool.self, forKey: .fenceActive)) ?? true
    }
}

struct BookChapterEnhancement: Codable, Hashable {
    var ok: Bool = true
    var blockedBySpoilerFence: Bool = false
    var bookId: Int = 0
    var chapterIndex: Int = 0
    var chapterTitle: String = ""
    var language: String = "ja"
    var genre: String = "general"
    var inlineCues: [BookEnhancementCue] = []
    var furiganaCues: [BookEnhancementFurigana] = []
    var lookup: [String: BookLookupEntry] = [:]
    var spoilerBoundary: BookSpoilerBoundary = BookSpoilerBoundary()

    init(
        ok: Bool = true,
        blockedBySpoilerFence: Bool = false,
        bookId: Int = 0,
        chapterIndex: Int = 0,
        chapterTitle: String = "",
        language: String = "ja",
        genre: String = "general",
        inlineCues: [BookEnhancementCue] = [],
        furiganaCues: [BookEnhancementFurigana] = [],
        lookup: [String: BookLookupEntry] = [:],
        spoilerBoundary: BookSpoilerBoundary = BookSpoilerBoundary()
    ) {
        self.ok = ok
        self.blockedBySpoilerFence = blockedBySpoilerFence
        self.bookId = bookId
        self.chapterIndex = chapterIndex
        self.chapterTitle = chapterTitle
        self.language = language
        self.genre = genre
        self.inlineCues = inlineCues
        self.furiganaCues = furiganaCues
        self.lookup = lookup
        self.spoilerBoundary = spoilerBoundary
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        blockedBySpoilerFence = (try? c.decodeIfPresent(Bool.self, forKey: .blockedBySpoilerFence)) ?? false
        bookId = (try? c.decodeIfPresent(Int.self, forKey: .bookId)) ?? 0
        chapterIndex = (try? c.decodeIfPresent(Int.self, forKey: .chapterIndex)) ?? 0
        chapterTitle = (try? c.decodeIfPresent(String.self, forKey: .chapterTitle)) ?? ""
        language = (try? c.decodeIfPresent(String.self, forKey: .language)) ?? "ja"
        genre = (try? c.decodeIfPresent(String.self, forKey: .genre)) ?? "general"
        inlineCues = (try? c.decodeIfPresent([BookEnhancementCue].self, forKey: .inlineCues)) ?? []
        furiganaCues = (try? c.decodeIfPresent([BookEnhancementFurigana].self, forKey: .furiganaCues)) ?? []
        lookup = (try? c.decodeIfPresent([String: BookLookupEntry].self, forKey: .lookup)) ?? [:]
        spoilerBoundary = (try? c.decodeIfPresent(BookSpoilerBoundary.self, forKey: .spoilerBoundary)) ?? BookSpoilerBoundary()
    }

    func match(quote: String) -> BookLookupEntry? {
        let q = quote.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty else { return nil }
        if let hit = lookup[q] { return hit }

        let sentencePunct = CharacterSet(charactersIn: "。！？!?")
        let isLongSentence = q.count >= 14
            || q.unicodeScalars.contains(where: { sentencePunct.contains($0) })
            || q.split(whereSeparator: { $0.isWhitespace }).count >= 4
        if isLongSentence {
            var bestSent: (Int, BookLookupEntry)?
            for (k, v) in lookup where k.count >= 10 && (q.contains(k) || k.contains(q)) {
                let sc = min(k.count, q.count)
                if bestSent == nil || sc > bestSent!.0 { bestSent = (sc, v) }
            }
            return bestSent?.1
        }

        var best: (Int, BookLookupEntry)?
        for (k, v) in lookup where !k.isEmpty && (q.contains(k) || k.contains(q)) {
            let sc = k.contains(q) ? q.count : k.count
            if sc * 2 < max(k.count, q.count) { continue }
            if best == nil || sc > best!.0 { best = (sc, v) }
        }
        if let best { return best.1 }
        if let cue = inlineCues.first(where: { !$0.surface.isEmpty && (q.contains($0.surface) || $0.surface.contains(q)) }) {
            return BookLookupEntry(targetKind: "grammar", targetKey: cue.patternKey, lang: language,
                                   surface: cue.surface, l1: cue.l1, l2: cue.l2, l3: cue.l3, l4: cue.l4)
        }
        return nil
    }
}

struct BookExplainEnvelope: Decodable {
    var ok: Bool = true
    var blockedBySpoilerFence: Bool = false
    var source: String = ""
    var entry: BookLookupEntry

    enum CodingKeys: String, CodingKey {
        case ok, blockedBySpoilerFence, source, entry
    }

    init(ok: Bool = true, blockedBySpoilerFence: Bool = false, source: String = "", entry: BookLookupEntry) {
        self.ok = ok
        self.blockedBySpoilerFence = blockedBySpoilerFence
        self.source = source
        self.entry = entry
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        blockedBySpoilerFence = (try? c.decodeIfPresent(Bool.self, forKey: .blockedBySpoilerFence)) ?? false
        source = (try? c.decodeIfPresent(String.self, forKey: .source)) ?? ""
        entry = (try? c.decodeIfPresent(BookLookupEntry.self, forKey: .entry)) ?? BookLookupEntry()
    }
}

struct BookDictStatus: Decodable, Hashable {
    var ready: Bool = false
    var sizeMb: Double = 0
    var jaEntries: Int = 0
    var enEntries: Int = 0
    var zhEntries: Int = 0

    enum CodingKeys: String, CodingKey { case ready, sizeMb, jaEntries, enEntries, zhEntries }

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ready = (try? c.decodeIfPresent(Bool.self, forKey: .ready)) ?? false
        sizeMb = (try? c.decodeIfPresent(Double.self, forKey: .sizeMb)) ?? 0
        jaEntries = (try? c.decodeIfPresent(Int.self, forKey: .jaEntries)) ?? 0
        enEntries = (try? c.decodeIfPresent(Int.self, forKey: .enEntries)) ?? 0
        zhEntries = (try? c.decodeIfPresent(Int.self, forKey: .zhEntries)) ?? 0
    }
}

struct BookLockedWord: Decodable, Hashable, Identifiable {
    var lemma: String = ""
    var note: String = ""
    var id: String { lemma }

    enum CodingKeys: String, CodingKey { case lemma, note }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        lemma = (try? c.decodeIfPresent(String.self, forKey: .lemma)) ?? ""
        note = (try? c.decodeIfPresent(String.self, forKey: .note)) ?? ""
    }
}

struct BookProfileLangStats: Decodable, Hashable {
    var trackedWords: Int = 0
    var kanjiKnownReadingGapCount: Int = 0
    var verificationPendingCount: Int = 0
    var measured: Bool? = nil
    var note: String = ""
    var userLocked: [BookLockedWord] = []

    enum CodingKeys: String, CodingKey {
        case trackedWords, kanjiKnownReadingGapCount, verificationPendingCount, measured, note, userLocked
    }

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        trackedWords = (try? c.decodeIfPresent(Int.self, forKey: .trackedWords)) ?? 0
        kanjiKnownReadingGapCount = (try? c.decodeIfPresent(Int.self, forKey: .kanjiKnownReadingGapCount)) ?? 0
        verificationPendingCount = (try? c.decodeIfPresent(Int.self, forKey: .verificationPendingCount)) ?? 0
        measured = try? c.decodeIfPresent(Bool.self, forKey: .measured)
        note = (try? c.decodeIfPresent(String.self, forKey: .note)) ?? ""
        userLocked = (try? c.decodeIfPresent([BookLockedWord].self, forKey: .userLocked)) ?? []
    }
}

struct BookProfileLanguages: Decodable, Hashable {
    var ja: BookProfileLangStats = BookProfileLangStats()
    var en: BookProfileLangStats = BookProfileLangStats()
    var zh: BookProfileLangStats = BookProfileLangStats()

    enum CodingKeys: String, CodingKey { case ja, en, zh }

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ja = (try? c.decodeIfPresent(BookProfileLangStats.self, forKey: .ja)) ?? BookProfileLangStats()
        en = (try? c.decodeIfPresent(BookProfileLangStats.self, forKey: .en)) ?? BookProfileLangStats()
        zh = (try? c.decodeIfPresent(BookProfileLangStats.self, forKey: .zh)) ?? BookProfileLangStats()
    }
}

struct BookProfileConcept: Decodable, Hashable, Identifiable {
    var conceptKey: String = ""
    var label: String = ""
    var domain: String = ""
    var tier: String = "partial"
    var id: String { conceptKey }

    enum CodingKeys: String, CodingKey { case conceptKey, label, domain, tier }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        conceptKey = (try? c.decodeIfPresent(String.self, forKey: .conceptKey)) ?? ""
        label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? ""
        domain = (try? c.decodeIfPresent(String.self, forKey: .domain)) ?? ""
        tier = (try? c.decodeIfPresent(String.self, forKey: .tier)) ?? "partial"
    }
}

struct BookCalibrationChoice: Decodable, Hashable, Identifiable {
    var action: String = ""
    var label: String = ""
    var id: String { action }
}

struct BookCalibrationItem: Decodable, Hashable, Identifiable {
    var targetKind: String = "lexicon"
    var lang: String = "ja"
    var lemma: String = ""
    var reading: String = ""
    var question: String = ""
    var choices: [BookCalibrationChoice] = []
    var id: String { "\(lang):\(lemma)" }

    enum CodingKeys: String, CodingKey { case targetKind, lang, lemma, reading, question, choices }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        targetKind = (try? c.decodeIfPresent(String.self, forKey: .targetKind)) ?? "lexicon"
        lang = (try? c.decodeIfPresent(String.self, forKey: .lang)) ?? "ja"
        lemma = (try? c.decodeIfPresent(String.self, forKey: .lemma)) ?? ""
        reading = (try? c.decodeIfPresent(String.self, forKey: .reading)) ?? ""
        question = (try? c.decodeIfPresent(String.self, forKey: .question)) ?? ""
        choices = (try? c.decodeIfPresent([BookCalibrationChoice].self, forKey: .choices)) ?? []
    }
}

struct BookProfileSummary: Decodable, Hashable {
    var ok: Bool = true
    var dictStatus: BookDictStatus = BookDictStatus()
    var languages: BookProfileLanguages = BookProfileLanguages()
    var concepts: [BookProfileConcept] = []
    var calibration: [BookCalibrationItem] = []

    enum CodingKeys: String, CodingKey { case ok, dictStatus, languages, concepts, calibration }

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        dictStatus = (try? c.decodeIfPresent(BookDictStatus.self, forKey: .dictStatus)) ?? BookDictStatus()
        languages = (try? c.decodeIfPresent(BookProfileLanguages.self, forKey: .languages)) ?? BookProfileLanguages()
        concepts = (try? c.decodeIfPresent([BookProfileConcept].self, forKey: .concepts)) ?? []
        calibration = (try? c.decodeIfPresent([BookCalibrationItem].self, forKey: .calibration)) ?? []
    }
}

// MARK: - 跨端防覆盖、整书增强包、全局笔记统计、离线词典与 Fish Audio 听书契约

struct BookProgressReceipt: Decodable {
    var ok: Bool = true
    var state: BookReadingState = BookReadingState()
    var countedSeconds: Int = 0
    var positionConflict: Bool = false
    var remoteState: BookReadingState?

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        state = (try? c.decodeIfPresent(BookReadingState.self, forKey: .state)) ?? BookReadingState()
        countedSeconds = (try? c.decodeIfPresent(Int.self, forKey: .countedSeconds)) ?? 0
        positionConflict = (try? c.decodeIfPresent(Bool.self, forKey: .positionConflict)) ?? false
        remoteState = try? c.decodeIfPresent(BookReadingState.self, forKey: .remoteState)
    }

    enum CodingKeys: String, CodingKey {
        case ok, state, countedSeconds, positionConflict, remoteState
    }
}

struct BookUpdateEnvelope: Decodable {
    var ok: Bool = true
    var book: LibraryBook
}

struct BookEnhancementBundle: Decodable {
    var ok: Bool = true
    var bookId: Int = 0
    var language: String = "ja"
    var genre: String = "general"
    var spoilerBoundary: BookSpoilerBoundary = BookSpoilerBoundary()
    var chapters: [BookChapterEnhancement] = []

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        bookId = (try? c.decodeIfPresent(Int.self, forKey: .bookId)) ?? 0
        language = (try? c.decodeIfPresent(String.self, forKey: .language)) ?? "ja"
        genre = (try? c.decodeIfPresent(String.self, forKey: .genre)) ?? "general"
        spoilerBoundary = (try? c.decodeIfPresent(BookSpoilerBoundary.self, forKey: .spoilerBoundary)) ?? BookSpoilerBoundary()
        chapters = (try? c.decodeIfPresent([BookChapterEnhancement].self, forKey: .chapters)) ?? []
    }

    enum CodingKeys: String, CodingKey {
        case ok, bookId, language, genre, spoilerBoundary, chapters
    }
}

struct BookGlobalNote: Decodable, Identifiable, Hashable {
    var id: Int
    var bookId: Int = 0
    var bookTitle: String = ""
    var bookAuthors: String = ""
    var cfi: String = ""
    var quote: String = ""
    var note: String = ""
    var chapterTitle: String = ""
    var color: String = "amber"
    var createdAt: String?
    var updatedAt: String?

    init(
        id: Int,
        bookId: Int = 0,
        bookTitle: String = "",
        bookAuthors: String = "",
        cfi: String = "",
        quote: String = "",
        note: String = "",
        chapterTitle: String = "",
        color: String = "amber",
        createdAt: String? = nil,
        updatedAt: String? = nil
    ) {
        self.id = id
        self.bookId = bookId
        self.bookTitle = bookTitle
        self.bookAuthors = bookAuthors
        self.cfi = cfi
        self.quote = quote
        self.note = note
        self.chapterTitle = chapterTitle
        self.color = color
        self.createdAt = createdAt
        self.updatedAt = updatedAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(Int.self, forKey: .id)
        bookId = (try? c.decodeIfPresent(Int.self, forKey: .bookId)) ?? 0
        bookTitle = (try? c.decodeIfPresent(String.self, forKey: .bookTitle)) ?? ""
        bookAuthors = (try? c.decodeIfPresent(String.self, forKey: .bookAuthors)) ?? ""
        cfi = (try? c.decodeIfPresent(String.self, forKey: .cfi)) ?? ""
        quote = (try? c.decodeIfPresent(String.self, forKey: .quote)) ?? ""
        note = (try? c.decodeIfPresent(String.self, forKey: .note)) ?? ""
        chapterTitle = (try? c.decodeIfPresent(String.self, forKey: .chapterTitle)) ?? ""
        color = (try? c.decodeIfPresent(String.self, forKey: .color)) ?? "amber"
        createdAt = try? c.decodeIfPresent(String.self, forKey: .createdAt)
        updatedAt = try? c.decodeIfPresent(String.self, forKey: .updatedAt)
    }

    enum CodingKeys: String, CodingKey {
        case id, bookId, bookTitle, bookAuthors, cfi, quote, note, chapterTitle, color, createdAt, updatedAt
    }
}

struct BookGlobalNotesEnvelope: Decodable {
    var ok: Bool = true
    var total: Int = 0
    var notes: [BookGlobalNote] = []

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        total = (try? c.decodeIfPresent(Int.self, forKey: .total)) ?? 0
        notes = (try? c.decodeIfPresent([BookGlobalNote].self, forKey: .notes)) ?? []
    }

    enum CodingKeys: String, CodingKey { case ok, total, notes }
}

struct BookReadingStats: Decodable, Hashable {
    struct DailyPoint: Decodable, Hashable, Identifiable {
        var day: String
        var seconds: Int
        var id: String { day }

        init(day: String, seconds: Int) {
            self.day = day
            self.seconds = seconds
        }

        enum CodingKeys: String, CodingKey { case day, date, seconds }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            day = (try? c.decodeIfPresent(String.self, forKey: .date))
                ?? (try? c.decodeIfPresent(String.self, forKey: .day))
                ?? ""
            seconds = (try? c.decodeIfPresent(Int.self, forKey: .seconds)) ?? 0
        }
    }
    struct TopBook: Decodable, Hashable, Identifiable {
        var id: Int
        var title: String
        var authors: String
        var totalSeconds: Int
        var fraction: Double
        var readingStatus: String
        var lastReadAt: String?

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            id = try c.decode(Int.self, forKey: .id)
            title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
            authors = (try? c.decodeIfPresent(String.self, forKey: .authors)) ?? ""
            totalSeconds = (try? c.decodeIfPresent(Int.self, forKey: .totalSeconds)) ?? 0
            fraction = (try? c.decodeIfPresent(Double.self, forKey: .fraction)) ?? 0
            readingStatus = (try? c.decodeIfPresent(String.self, forKey: .readingStatus)) ?? "reading"
            lastReadAt = try? c.decodeIfPresent(String.self, forKey: .lastReadAt)
        }
        enum CodingKeys: String, CodingKey { case id, title, authors, totalSeconds, fraction, readingStatus, lastReadAt }
    }

    var ok: Bool = true
    var totalSeconds: Int = 0
    var totalBooks: Int = 0
    var finishedBooks: Int = 0
    var totalHighlights: Int = 0
    var streakDays: Int = 0
    var daily: [DailyPoint] = []
    var topBooks: [TopBook] = []

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        totalSeconds = (try? c.decodeIfPresent(Int.self, forKey: .totalSeconds)) ?? 0
        totalBooks = (try? c.decodeIfPresent(Int.self, forKey: .totalBooks)) ?? 0
        finishedBooks = (try? c.decodeIfPresent(Int.self, forKey: .finishedBooks)) ?? 0
        totalHighlights = (try? c.decodeIfPresent(Int.self, forKey: .totalHighlights))
            ?? (try? c.decodeIfPresent(Int.self, forKey: .highlightsCount))
            ?? 0
        streakDays = (try? c.decodeIfPresent(Int.self, forKey: .streakDays)) ?? 0
        daily = (try? c.decodeIfPresent([DailyPoint].self, forKey: .daily)) ?? []
        topBooks = (try? c.decodeIfPresent([TopBook].self, forKey: .topBooks)) ?? []
    }

    enum CodingKeys: String, CodingKey {
        case ok, totalSeconds, totalBooks, finishedBooks, totalHighlights, highlightsCount, streakDays, daily, topBooks
    }
}

struct BookMobileDictStatus: Decodable, Hashable {
    var ready: Bool = false
    var sizeMb: Double = 0
    var gzipBytes: Int = 0
    var schemaVersion: Int = 1
    var jaEntries: Int = 0
    var enEntries: Int = 0
    var zhEntries: Int = 0

    init() {}
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ready = (try? c.decodeIfPresent(Bool.self, forKey: .ready)) ?? false
        sizeMb = (try? c.decodeIfPresent(Double.self, forKey: .sizeMb)) ?? 0
        gzipBytes = (try? c.decodeIfPresent(Int.self, forKey: .gzipBytes)) ?? 0
        schemaVersion = (try? c.decodeIfPresent(Int.self, forKey: .schemaVersion)) ?? 1
        jaEntries = (try? c.decodeIfPresent(Int.self, forKey: .jaEntries)) ?? 0
        enEntries = (try? c.decodeIfPresent(Int.self, forKey: .enEntries)) ?? 0
        zhEntries = (try? c.decodeIfPresent(Int.self, forKey: .zhEntries)) ?? 0
    }
    enum CodingKeys: String, CodingKey { case ready, sizeMb, gzipBytes, schemaVersion, jaEntries, enEntries, zhEntries }
}

struct BookTTSVoice: Codable, Hashable, Identifiable {
    var id: String { referenceId.isEmpty ? "__default__" : referenceId }
    var name: String = ""
    var referenceId: String = ""
    var lang: String = "ja"
    var description: String = ""
    var sampleAudio: String = ""
    var category: String = "anime"
    var gender: String = "neutral"
    var archetype: String = ""
    var provider: String = "fish-audio"
    var builtin: Bool = false

    init(
        name: String,
        referenceId: String,
        lang: String = "ja",
        description: String = "",
        sampleAudio: String = "",
        category: String = "anime",
        gender: String = "neutral",
        archetype: String = "",
        provider: String = "fish-audio",
        builtin: Bool = false
    ) {
        self.name = name
        self.referenceId = referenceId
        self.lang = lang
        self.description = description
        self.sampleAudio = sampleAudio
        self.category = category
        self.gender = gender
        self.archetype = archetype
        self.provider = provider
        self.builtin = builtin
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? ""
        let rawRef = ((try? c.decodeIfPresent(String.self, forKey: .referenceId)) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let rawId = ((try? c.decodeIfPresent(String.self, forKey: .rawId)) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        referenceId = rawRef.isEmpty ? rawId : rawRef
        lang = (try? c.decodeIfPresent(String.self, forKey: .lang)) ?? "ja"
        description = (try? c.decodeIfPresent(String.self, forKey: .description)) ?? ""
        sampleAudio = (try? c.decodeIfPresent(String.self, forKey: .sampleAudio)) ?? ""
        let rawProvider = ((try? c.decodeIfPresent(String.self, forKey: .provider)) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        provider = rawProvider.isEmpty ? (referenceId.hasSuffix("Neural") ? "edge-neural" : "fish-audio") : rawProvider
        if let b = try? c.decodeIfPresent(Bool.self, forKey: .builtin) {
            builtin = b
        } else if let s = try? c.decodeIfPresent(String.self, forKey: .builtin) {
            builtin = (s == "1" || s.lowercased() == "true")
        } else {
            builtin = referenceId.isEmpty
        }
        category = (try? c.decodeIfPresent(String.self, forKey: .category)) ?? (referenceId.isEmpty ? "default" : (builtin ? "anime" : "custom"))
        gender = (try? c.decodeIfPresent(String.self, forKey: .gender)) ?? "neutral"
        archetype = (try? c.decodeIfPresent(String.self, forKey: .archetype)) ?? ""
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(name, forKey: .name)
        try c.encode(referenceId, forKey: .referenceId)
        try c.encode(referenceId, forKey: .rawId)
        try c.encode(lang, forKey: .lang)
        try c.encode(description, forKey: .description)
        try c.encode(sampleAudio, forKey: .sampleAudio)
        try c.encode(category, forKey: .category)
        try c.encode(gender, forKey: .gender)
        try c.encode(archetype, forKey: .archetype)
        try c.encode(provider, forKey: .provider)
        try c.encode(builtin, forKey: .builtin)
    }

    enum CodingKeys: String, CodingKey {
        case name, referenceId, lang, description, sampleAudio, category, gender, archetype, provider, builtin
        case rawId = "id"
    }

    static let edgePresets: [BookTTSVoice] = [
        BookTTSVoice(name: "七海 Nanami", referenceId: "ja-JP-NanamiNeural", lang: "ja", description: "微软极稳 · 自然温润日语女声，长听零突兀", sampleAudio: "/api/books/tts/preview?model=edge-neural&voice=ja-JP-NanamiNeural", category: "narration", gender: "female", archetype: "narrator", provider: "edge-neural", builtin: true),
        BookTTSVoice(name: "圭太 Keita", referenceId: "ja-JP-KeitaNeural", lang: "ja", description: "微软极稳 · 清爽沉稳日语男声，适合旁白或男主", sampleAudio: "/api/books/tts/preview?model=edge-neural&voice=ja-JP-KeitaNeural", category: "supporting", gender: "male", archetype: "male_calm", provider: "edge-neural", builtin: true),
        BookTTSVoice(name: "晓晓", referenceId: "zh-CN-XiaoxiaoNeural", lang: "zh", description: "微软极稳 · 温暖自然的中文小说女声，长听不累", sampleAudio: "/api/books/tts/preview?model=edge-neural&voice=zh-CN-XiaoxiaoNeural", category: "narration", gender: "female", archetype: "narrator", provider: "edge-neural", builtin: true),
        BookTTSVoice(name: "云希", referenceId: "zh-CN-YunxiNeural", lang: "zh", description: "微软极稳 · 流畅自然中文小说男声", sampleAudio: "/api/books/tts/preview?model=edge-neural&voice=zh-CN-YunxiNeural", category: "supporting", gender: "male", archetype: "male_young", provider: "edge-neural", builtin: true),
        BookTTSVoice(name: "晓伊", referenceId: "zh-CN-XiaoyiNeural", lang: "zh", description: "微软极稳 · 轻快柔和少女叙事女声", sampleAudio: "/api/books/tts/preview?model=edge-neural&voice=zh-CN-XiaoyiNeural", category: "anime", gender: "female", archetype: "female_young", provider: "edge-neural", builtin: true),
        BookTTSVoice(name: "云健", referenceId: "zh-CN-YunjianNeural", lang: "zh", description: "微软极稳 · 沉稳有磁性的小说播音男声", sampleAudio: "/api/books/tts/preview?model=edge-neural&voice=zh-CN-YunjianNeural", category: "supporting", gender: "male", archetype: "male_mature", provider: "edge-neural", builtin: true),
        BookTTSVoice(name: "云扬", referenceId: "zh-CN-YunyangNeural", lang: "zh", description: "微软极稳 · 专业电台新闻播音腔", sampleAudio: "/api/books/tts/preview?model=edge-neural&voice=zh-CN-YunyangNeural", category: "narration", gender: "male", archetype: "narrator", provider: "edge-neural", builtin: true),
        BookTTSVoice(name: "Ava", referenceId: "en-US-AvaMultilingualNeural", lang: "en", description: "微软极稳 · 自然流畅英文及多语朗读女声", sampleAudio: "/api/books/tts/preview?model=edge-neural&voice=en-US-AvaMultilingualNeural", category: "narration", gender: "female", archetype: "narrator", provider: "edge-neural", builtin: true),
    ]

    static var builtinPresets: [BookTTSVoice] { curatedFishPresets }
}

struct BookTTSCatalogEnvelope: Decodable {
    var ok: Bool = true
    var voices: [BookTTSVoice] = []

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        voices = (try? c.decodeIfPresent([BookTTSVoice].self, forKey: .voices)) ?? []
    }

    enum CodingKeys: String, CodingKey { case ok, voices }
}

struct BookTTSVoicesEnvelope: Decodable {
    var ok: Bool = true
    var models: [String] = ["irodori-v5", "s3-pro-free", "s2.1-pro-free", "edge-neural"]
    var defaultModel: String = "s3-pro-free"
    var voices: [BookTTSVoice] = []
    var edgeVoices: [BookTTSVoice] = []
    var defaults: BookTTSDefaults = BookTTSDefaults()

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        models = (try? c.decodeIfPresent([String].self, forKey: .models)) ?? ["irodori-v5", "s3-pro-free", "s2.1-pro-free", "edge-neural"]
        defaultModel = (try? c.decodeIfPresent(String.self, forKey: .defaultModel)) ?? "s3-pro-free"
        voices = (try? c.decodeIfPresent([BookTTSVoice].self, forKey: .voices)) ?? []
        edgeVoices = (try? c.decodeIfPresent([BookTTSVoice].self, forKey: .edgeVoices)) ?? []
        defaults = (try? c.decodeIfPresent(BookTTSDefaults.self, forKey: .defaults)) ?? BookTTSDefaults()
    }

    enum CodingKeys: String, CodingKey { case ok, models, defaultModel, voices, edgeVoices, defaults }
}

struct MangaShelf: Decodable {
    let items: [MangaTitle]
}

struct MangaTitle: Codable, Identifiable, Hashable, Sendable {
    struct Progress: Codable, Hashable, Sendable {
        struct Chapter: Codable, Hashable, Sendable {
            var id: Int? = nil
            var title: String
        }
        var chapter: Chapter
        var page: Int
        var count: Int
        var at: Double
    }
    var id: Int
    var title: String
    var lang: String
    var pinned: Bool? = nil
    var progress: Progress? = nil
    var addedAt: Double? = nil
    var marks: [String: Progress]? = nil
    var positions: [String: [Int]]? = nil

    // Only the shelf projection uses negative IDs. Never put these rows into
    // the file library, its download queue or its reading progress outbox.
    var shelfRow: LibraryBook? {
        guard id > 0, pinned ?? (progress != nil) else { return nil }
        var row = LibraryBook(id: -id, title: title, authors: "漫画", fileExtension: "manga", readable: false)
        row.fileExists = false
        row.downloadUrl = ""
        row.coverUrl = "/api/books/manga/\(id)/cover"
        row.readingStatus = progress == nil ? "want" : "reading"
        row.createdAt = addedAt.map { Date(timeIntervalSince1970: $0 / 1000).ISO8601Format() }
        if let p = progress, p.count > 0, (0..<p.count).contains(p.page) {
            row.reading.fraction = Double(p.page + 1) / Double(p.count)
            row.reading.lastReadAt = Date(timeIntervalSince1970: p.at / 1000).ISO8601Format()
            row.reading.chapterTitle = "\(p.chapter.title) · \(p.page + 1) / \(p.count) 页"
        }
        return row
    }
    func route(resume: Bool) -> [URLQueryItem] {
        var items = [URLQueryItem(name: "entry", value: "book"), URLQueryItem(name: "id", value: String(id)),
                     URLQueryItem(name: "title", value: title), URLQueryItem(name: "lang", value: lang)]
        if resume { items.append(URLQueryItem(name: "resume", value: "1")) }
        return items
    }
}

// Collapse after filtering so a single matching volume stays directly accessible.
struct BookShelfGroups {
    let rows: [LibraryBook]
    let volumes: [String: [LibraryBook]]

    init(_ books: [LibraryBook]) {
        var groups = [String: [LibraryBook]]()
        for book in books {
            if let key = book.series?.key { groups[key, default: []].append(book) }
        }
        let sets = groups.filter { _, group in
            Set(group.compactMap { $0.series?.sortKey }).count > 1
        }.mapValues { group in group.sorted { ($0.series?.sortKey ?? 0) < ($1.series?.sortKey ?? 0) } }
        volumes = sets
        var seen = Set<String>()
        rows = books.filter { book in
            guard let key = book.series?.key, sets[key] != nil else { return true }
            return seen.insert(key).inserted
        }
    }
}
