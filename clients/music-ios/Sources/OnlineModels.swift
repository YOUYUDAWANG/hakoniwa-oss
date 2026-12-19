import Foundation
import SwiftUI

enum PlayerDisplayMode: String, CaseIterable, Sendable {
    case cover
    case lyrics
    case art
}

enum ArtLyricStyle: String, CaseIterable, Identifiable, Sendable {
    case caption
    case vertical
    case pureArt

    var usesMotionLayout: Bool { self == .caption }

    var id: String { rawValue }

    /// 兼容旧版本地持久化值（已裁撤的 4 套无意义样式统一落回「动态」）。
    init?(rawValue: String) {
        switch rawValue {
        case "caption", "lettering", "sampledInk", "storybook":
            self = .caption
        case "vertical":
            self = .vertical
        case "pureArt":
            self = .pureArt
        default:
            return nil
        }
    }

    var nextStyle: ArtLyricStyle {
        switch self {
        case .caption: .vertical
        case .vertical: .pureArt
        case .pureArt: .caption
        }
    }

    var label: String {
        switch self {
        case .caption: "动态歌词"
        case .vertical: "竖排歌词"
        case .pureArt: "隐藏歌词"
        }
    }

    var shortLabel: String {
        switch self {
        case .caption: "动态"
        case .vertical: "竖排"
        case .pureArt: "隐藏"
        }
    }

    var icon: String {
        switch self {
        case .caption: "text.quote"
        case .vertical: "text.word.spacing"
        case .pureArt: "eye.slash"
        }
    }
}

/// 曲绘三种版式界面：沉浸全幅（升级）/ 展廊装裱 / 杂志双幕
enum SongArtPresentationLayout: String, CaseIterable, Identifiable, Sendable {
    case cinema
    case gallery
    case split

    var id: String { rawValue }

    var label: String {
        switch self {
        case .cinema: "沉浸全幅"
        case .gallery: "展廊装裱"
        case .split: "杂志双幕"
        }
    }

    var shortLabel: String {
        switch self {
        case .cinema: "全幅"
        case .gallery: "展廊"
        case .split: "双幕"
        }
    }

    var icon: String {
        switch self {
        case .cinema: "rectangle.inset.filled"
        case .gallery: "photo.artframe"
        case .split: "rectangle.split.1x2"
        }
    }

    var next: SongArtPresentationLayout {
        switch self {
        case .cinema: .gallery
        case .gallery: .split
        case .split: .cinema
        }
    }
}

/// 沉浸曲绘元信息落款排版变体（自动按歌曲与画面构图变化）
enum SongArtColophonStyle: String, CaseIterable, Sendable {
    case mincho
    case swiss
    case verticalStamp

    static func resolved(forSongID songID: String, imageID: Int?, lyricStyleIsVertical: Bool) -> SongArtColophonStyle {
        if lyricStyleIsVertical {
            // 竖排歌词时在「对角竖印」与「明朝展签」间按曲目稳定变化
            let seed = abs(songID.hashValue ^ (imageID ?? 0))
            return seed % 2 == 0 ? .verticalStamp : .mincho
        }
        var h: UInt64 = 14695981039346656037
        for b in songID.utf8 {
            h ^= UInt64(b)
            h &*= 1099511628211
        }
        h ^= UInt64(bitPattern: Int64(imageID ?? 0))
        h ^= h >> 33
        h &*= 0xff51afd7ed558ccd
        h ^= h >> 33
        switch h % 3 {
        case 0: return .mincho
        case 1: return .swiss
        default: return .verticalStamp
        }
    }
}

enum YinqiAppearance: String, CaseIterable, Identifiable, Sendable {
    case light
    case dark
    case system

    var id: String { rawValue }

    var label: String {
        switch self {
        case .light: "浅色"
        case .dark: "深色"
        case .system: "跟随系统"
        }
    }

    var preferredColorScheme: ColorScheme? {
        switch self {
        case .light: .light
        case .dark: .dark
        case .system: nil
        }
    }
}

// MARK: - Online Search & Ingest Models

struct OnlineCard: Decodable, Identifiable, Equatable, Hashable, Sendable {
    let id: String
    let title: String
    let subtitle: String?
    let artist: String?
    let coverArt: String?
    let provider: String?
    let sourceLabel: String?
    let songCount: Int?
    let releaseDate: String?
    let inLibrary: Bool?
    let type: String?

    init(id: String, title: String, subtitle: String? = nil, artist: String? = nil, coverArt: String? = nil,
         provider: String? = "netease", sourceLabel: String? = nil, songCount: Int? = nil,
         releaseDate: String? = nil, inLibrary: Bool? = nil, type: String? = nil) {
        self.id = id
        self.title = title
        self.subtitle = subtitle
        self.artist = artist
        self.coverArt = coverArt
        self.provider = provider
        self.sourceLabel = sourceLabel
        self.songCount = songCount
        self.releaseDate = releaseDate
        self.inLibrary = inLibrary
        self.type = type
    }

    enum CodingKeys: String, CodingKey {
        case id, title, name, subtitle, artist, coverArt, provider, sourceLabel, songCount, releaseDate, inLibrary, type
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? UUID().uuidString
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title))
            ?? (try? c.decodeIfPresent(String.self, forKey: .name)) ?? ""
        self.subtitle = try? c.decodeIfPresent(String.self, forKey: .subtitle)
        self.artist = try? c.decodeIfPresent(String.self, forKey: .artist)
        self.coverArt = try? c.decodeIfPresent(String.self, forKey: .coverArt)
        self.provider = try? c.decodeIfPresent(String.self, forKey: .provider)
        self.sourceLabel = try? c.decodeIfPresent(String.self, forKey: .sourceLabel)
        self.songCount = try? c.decodeIfPresent(Int.self, forKey: .songCount)
        self.releaseDate = try? c.decodeIfPresent(String.self, forKey: .releaseDate)
        self.inLibrary = try? c.decodeIfPresent(Bool.self, forKey: .inLibrary)
        self.type = try? c.decodeIfPresent(String.self, forKey: .type)
    }
}

struct OnlineSearchBucket: Decodable, Sendable {
    let available: Bool?
    let tracks: [Song]
    let albums: [OnlineCard]
    let artists: [OnlineCard]
    let playlists: [OnlineCard]
    let warnings: [String]
    let pending: [String]

    enum CodingKeys: String, CodingKey {
        case available, tracks, albums, artists, playlists, warnings, pending
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.available = try? c.decodeIfPresent(Bool.self, forKey: .available)
        self.tracks = (try? c.decodeIfPresent([Song].self, forKey: .tracks)) ?? []
        self.albums = (try? c.decodeIfPresent([OnlineCard].self, forKey: .albums)) ?? []
        self.artists = (try? c.decodeIfPresent([OnlineCard].self, forKey: .artists)) ?? []
        self.playlists = (try? c.decodeIfPresent([OnlineCard].self, forKey: .playlists)) ?? []
        self.warnings = (try? c.decodeIfPresent([String].self, forKey: .warnings)) ?? []
        self.pending = (try? c.decodeIfPresent([String].self, forKey: .pending)) ?? []
    }
}

struct OnlineSearchResponse: Decodable, Sendable {
    let q: String
    let online: OnlineSearchBucket
}

struct IngestSubmitResponse: Decodable, Sendable {
    let ok: Bool?
    let duplicate: Bool?
    let libraryId: String?
    let detail: String?
    let jobId: String?

    enum CodingKeys: String, CodingKey {
        case ok, duplicate, libraryId, detail
        case jobId = "job_id"
    }
}

enum IngestJobControlAction: String, CaseIterable, Sendable {
    case pause
    case resume
    case exclude

    var label: String {
        switch self {
        case .pause: "暂停"
        case .resume: "恢复"
        case .exclude: "排除"
        }
    }
}

struct IngestJob: Decodable, Identifiable, Equatable, Sendable {
    let id: String
    let batch: String?
    let key: String?
    let ref: String?
    let title: String
    let artist: String
    let status: String
    let source: String?
    let detail: String?
    let libraryId: String?

    enum CodingKeys: String, CodingKey {
        case id, job_id, batch, key, ref, title, name, artist, status, state, source, provider, detail, message, error, controlReason, libraryId
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.batch = try? c.decodeIfPresent(String.self, forKey: .batch)
        self.key = try? c.decodeIfPresent(String.self, forKey: .key)
        self.ref = try? c.decodeIfPresent(String.self, forKey: .ref)
        if let s = try? c.decodeIfPresent(String.self, forKey: .id), !s.isEmpty {
            self.id = s
        } else if let n = try? c.decodeIfPresent(Int.self, forKey: .id) {
            self.id = String(n)
        } else if let s = try? c.decodeIfPresent(String.self, forKey: .job_id), !s.isEmpty {
            self.id = s
        } else if let b = self.batch, !b.isEmpty, let k = self.key, !k.isEmpty {
            self.id = "\(b):\(k)"
        } else {
            self.id = UUID().uuidString
        }
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title))
            ?? (try? c.decodeIfPresent(String.self, forKey: .name)) ?? "未命名"
        self.artist = (try? c.decodeIfPresent(String.self, forKey: .artist)) ?? ""
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status))
            ?? (try? c.decodeIfPresent(String.self, forKey: .state)) ?? "queued"
        self.source = (try? c.decodeIfPresent(String.self, forKey: .source))
            ?? (try? c.decodeIfPresent(String.self, forKey: .provider))
        self.detail = (try? c.decodeIfPresent(String.self, forKey: .detail))
            ?? (try? c.decodeIfPresent(String.self, forKey: .message))
            ?? (try? c.decodeIfPresent(String.self, forKey: .error))
            ?? (try? c.decodeIfPresent(String.self, forKey: .controlReason))
        self.libraryId = try? c.decodeIfPresent(String.self, forKey: .libraryId)
    }

    var isFailed: Bool {
        let s = status.lowercased()
        return s == "failed" || s == "error"
    }

    var isComplete: Bool {
        let s = status.lowercased()
        return s == "complete" || s == "completed" || s == "done"
    }

    var isPaused: Bool {
        status.lowercased() == "paused"
    }

    var isExcluded: Bool {
        let s = status.lowercased()
        return s == "excluded" || s == "cancelled" || s == "canceled"
    }

    var hasControlTarget: Bool {
        if let b = batch, !b.isEmpty, let k = key, !k.isEmpty { return true }
        return id.contains(":")
    }

    var canRetry: Bool {
        guard isFailed else { return false }
        return hasControlTarget
    }

    var canPause: Bool {
        hasControlTarget && !isComplete && !isFailed && !isPaused && !isExcluded
    }

    var canResume: Bool {
        hasControlTarget && (isPaused || isExcluded)
    }

    var canExclude: Bool {
        hasControlTarget && !isComplete && !isExcluded
    }

    /// 客户端在线歌曲 id 形如 online:<provider>:<rid>，服务端任务引用不带 online: 前缀。
    var resolvedRef: String? {
        if let ref, !ref.isEmpty { return ref }
        if let key, !key.isEmpty, key.contains(":") { return key }
        return nil
    }

    var statusLabel: String {
        switch status.lowercased() {
        case "complete", "completed", "done": "已入库"
        case "failed", "error": "失败"
        case "running", "downloading", "processing": "入库中"
        case "needs_metadata": "需补信息"
        case "paused": "已暂停"
        case "excluded": "已排除"
        case "cancelled", "canceled": "已取消"
        default: "排队中"
        }
    }
}

struct MusicSayOffer: Decodable, Equatable, Sendable {
    let id: String?
    let kind: String?
    let line: String

    enum CodingKeys: String, CodingKey { case id, kind, line }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        if let s = try? c.decodeIfPresent(String.self, forKey: .id) {
            self.id = s
        } else if let n = try? c.decodeIfPresent(Int.self, forKey: .id) {
            self.id = String(n)
        } else {
            self.id = nil
        }
        self.kind = try? c.decodeIfPresent(String.self, forKey: .kind)
        self.line = (try? c.decodeIfPresent(String.self, forKey: .line)) ?? ""
    }
}

struct MusicSayResponse: Decodable, Equatable, Sendable {
    let offer: MusicSayOffer?
    let reason: String?
}

struct IngestJobsResponse: Decodable, Sendable {
    let available: Bool?
    let jobs: [IngestJob]

    enum CodingKeys: String, CodingKey { case available, jobs }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.available = try? c.decodeIfPresent(Bool.self, forKey: .available)
        self.jobs = (try? c.decodeIfPresent([IngestJob].self, forKey: .jobs)) ?? []
    }
}

// MARK: - 4-Source Merged Artist Page Models

struct ArtistPageStats: Decodable, Equatable, Sendable {
    let songs: Int
    let inLibrary: Int
    let plays: Int
    let albums: Int

    init(songs: Int = 0, inLibrary: Int = 0, plays: Int = 0, albums: Int = 0) {
        self.songs = songs
        self.inLibrary = inLibrary
        self.plays = plays
        self.albums = albums
    }
}

struct MergedArtistAlbum: Decodable, Identifiable, Equatable, Sendable {
    let id: String
    let name: String
    let artist: String?
    let coverArt: String?
    let songCount: Int?
    let year: Int?
    let releaseDate: String?
    let kind: String?
    let inLibrary: Bool
    let provider: String?
    let sources: [String]

    enum CodingKeys: String, CodingKey {
        case id, name, title, artist, coverArt, songCount, year, releaseDate, kind, inLibrary, provider, sources
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? UUID().uuidString
        self.name = (try? c.decodeIfPresent(String.self, forKey: .name))
            ?? (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.artist = try? c.decodeIfPresent(String.self, forKey: .artist)
        self.coverArt = try? c.decodeIfPresent(String.self, forKey: .coverArt)
        self.songCount = try? c.decodeIfPresent(Int.self, forKey: .songCount)
        self.year = try? c.decodeIfPresent(Int.self, forKey: .year)
        self.releaseDate = try? c.decodeIfPresent(String.self, forKey: .releaseDate)
        self.kind = try? c.decodeIfPresent(String.self, forKey: .kind)
        self.inLibrary = (try? c.decodeIfPresent(Bool.self, forKey: .inLibrary)) ?? false
        self.provider = try? c.decodeIfPresent(String.self, forKey: .provider)
        self.sources = (try? c.decodeIfPresent([String].self, forKey: .sources)) ?? []
    }

    var resolvedCoverID: String? {
        if let coverArt, !coverArt.isEmpty { return coverArt }
        return inLibrary ? "al-\(id)" : nil
    }
}

struct MergedArtistResponse: Decodable, Sendable {
    let available: Bool?
    let name: String?
    let songs: [Song]
    let albums: [MergedArtistAlbum]
    let bio: String?
    let photo: String?
    let stats: ArtistPageStats?
    let hasMore: Bool?

    enum CodingKeys: String, CodingKey {
        case available, name, artist, songs, albums, bio, photo, stats, hasMore
    }

    private enum NestedArtistKeys: String, CodingKey {
        case name
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.available = try? c.decodeIfPresent(Bool.self, forKey: .available)
        let topName = try? c.decodeIfPresent(String.self, forKey: .name)
        let nestedName = (try? c.nestedContainer(keyedBy: NestedArtistKeys.self, forKey: .artist))
            .flatMap { try? $0.decodeIfPresent(String.self, forKey: .name) }
        if let topName, !topName.isEmpty {
            self.name = topName
        } else if let nestedName, !nestedName.isEmpty {
            self.name = nestedName
        } else {
            self.name = topName ?? nestedName
        }
        self.songs = (try? c.decodeIfPresent([Song].self, forKey: .songs)) ?? []
        self.albums = (try? c.decodeIfPresent([MergedArtistAlbum].self, forKey: .albums)) ?? []
        self.bio = try? c.decodeIfPresent(String.self, forKey: .bio)
        self.photo = try? c.decodeIfPresent(String.self, forKey: .photo)
        self.stats = try? c.decodeIfPresent(ArtistPageStats.self, forKey: .stats)
        self.hasMore = try? c.decodeIfPresent(Bool.self, forKey: .hasMore)
    }
}

struct ArtistLookupResponse: Decodable, Sendable {
    struct LocalRef: Decodable, Sendable { let id: String; let name: String }
    struct OnlineRef: Decodable, Sendable { let provider: String; let id: String; let name: String }
    let library: LocalRef?
    let online: OnlineRef?
}

// MARK: - Song Art (曲绘) & Similar Songs Models

enum SongArtAspectPreset: String, CaseIterable, Identifiable, Sendable {
    case mobileFull = "852x1846"
    case poster2x3 = "1024x1536"
    case desktop3x2 = "1536x1024"

    var id: String { rawValue }
    var sizeParam: String { rawValue }
    var isPortrait: Bool { self != .desktop3x2 }

    var title: String {
        switch self {
        case .mobileFull: "手机满屏 9:19.5"
        case .poster2x3: "竖版海报 2:3"
        case .desktop3x2: "桌面横屏 3:2"
        }
    }

    var icon: String {
        switch self {
        case .mobileFull: "iphone"
        case .poster2x3: "rectangle.portrait"
        case .desktop3x2: "laptopcomputer"
        }
    }

    var submitLabel: String {
        switch self {
        case .mobileFull: "开始画 9:19.5 手机满屏曲绘"
        case .poster2x3: "开始画 2:3 竖版海报曲绘"
        case .desktop3x2: "开始画 3:2 桌面横屏曲绘"
        }
    }
}

struct SongArtCreationParam: Codable, Identifiable, Equatable, Sendable {
    let key: String
    let label: String
    let value: String
    var id: String { key }
}

struct SongArtImage: Codable, Identifiable, Equatable, Sendable {
    let imageId: Int
    let url: String
    let thumbUrl: String?
    let width: Int?
    let height: Int?
    let orientation: String?
    let lyricSide: String?
    let styleLabel: String?
    let rating: Int?
    let defectTags: [String]
    let tasteTags: [String]
    let starred: Bool?
    let styleKey: String?
    let isCover: Bool?
    let archived: Bool?
    let sourceSongId: String?
    let sourceSongTitle: String?
    let isAlbumAmbient: Bool?
    let formLabel: String?
    let ideaCast: [String: [String]]?
    let creationParams: [SongArtCreationParam]

    var id: Int { imageId }
    var isPortrait: Bool {
        if let o = orientation?.lowercased(), !o.isEmpty {
            return o == "portrait"
        }
        guard let w = width, let h = height, w > 0, h > 0 else { return false }
        return h > w
    }

    var displayCreationParams: [SongArtCreationParam] {
        if !creationParams.isEmpty { return creationParams }
        var fallback: [SongArtCreationParam] = []
        if let formLabel, !formLabel.isEmpty {
            fallback.append(SongArtCreationParam(key: "form", label: "曲绘模式", value: formLabel))
        }
        if let styleLabel, !styleLabel.isEmpty {
            fallback.append(SongArtCreationParam(key: "style", label: "画风", value: styleLabel))
        }
        if let w = width, let h = height, w > 0, h > 0 {
            let orientLbl = isPortrait ? "竖屏" : "横屏"
            fallback.append(SongArtCreationParam(key: "size", label: "画幅", value: "\(w) × \(h)（\(orientLbl)）"))
        }
        return fallback
    }

    init(imageId: Int, url: String, thumbUrl: String? = nil, width: Int? = nil, height: Int? = nil,
         orientation: String? = nil, lyricSide: String? = nil, styleLabel: String? = nil, rating: Int? = nil,
         defectTags: [String] = [], tasteTags: [String] = [],
         starred: Bool? = nil, styleKey: String? = nil, isCover: Bool? = nil, archived: Bool? = nil,
         sourceSongId: String? = nil, sourceSongTitle: String? = nil, isAlbumAmbient: Bool? = nil,
         formLabel: String? = nil, ideaCast: [String: [String]]? = nil,
         creationParams: [SongArtCreationParam] = []) {
        self.imageId = imageId
        self.url = url
        self.thumbUrl = thumbUrl
        self.width = width
        self.height = height
        self.orientation = orientation
        self.lyricSide = lyricSide
        self.styleLabel = styleLabel
        self.rating = rating
        self.defectTags = defectTags
        self.tasteTags = tasteTags
        self.starred = starred
        self.styleKey = styleKey
        self.isCover = isCover
        self.archived = archived
        self.sourceSongId = sourceSongId
        self.sourceSongTitle = sourceSongTitle
        self.isAlbumAmbient = isAlbumAmbient
        self.formLabel = formLabel
        self.ideaCast = ideaCast
        self.creationParams = creationParams
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.imageId = (try? c.decodeIfPresent(Int.self, forKey: .imageId)) ?? 0
        self.url = (try? c.decodeIfPresent(String.self, forKey: .url)) ?? ""
        self.thumbUrl = try? c.decodeIfPresent(String.self, forKey: .thumbUrl)
        self.width = try? c.decodeIfPresent(Int.self, forKey: .width)
        self.height = try? c.decodeIfPresent(Int.self, forKey: .height)
        self.orientation = try? c.decodeIfPresent(String.self, forKey: .orientation)
        self.lyricSide = try? c.decodeIfPresent(String.self, forKey: .lyricSide)
        self.styleLabel = try? c.decodeIfPresent(String.self, forKey: .styleLabel)
        self.rating = try? c.decodeIfPresent(Int.self, forKey: .rating)
        self.defectTags = (try? c.decodeIfPresent([String].self, forKey: .defectTags)) ?? []
        self.tasteTags = (try? c.decodeIfPresent([String].self, forKey: .tasteTags)) ?? []
        self.starred = try? c.decodeIfPresent(Bool.self, forKey: .starred)
        self.styleKey = try? c.decodeIfPresent(String.self, forKey: .styleKey)
        self.isCover = try? c.decodeIfPresent(Bool.self, forKey: .isCover)
        self.archived = try? c.decodeIfPresent(Bool.self, forKey: .archived)
        self.sourceSongId = try? c.decodeIfPresent(String.self, forKey: .sourceSongId)
        self.sourceSongTitle = try? c.decodeIfPresent(String.self, forKey: .sourceSongTitle)
        self.isAlbumAmbient = try? c.decodeIfPresent(Bool.self, forKey: .isAlbumAmbient)
        self.formLabel = try? c.decodeIfPresent(String.self, forKey: .formLabel)
        self.ideaCast = try? c.decodeIfPresent([String: [String]].self, forKey: .ideaCast)
        self.creationParams = (try? c.decodeIfPresent([SongArtCreationParam].self, forKey: .creationParams)) ?? []
    }

    func withRating(_ newRating: Int) -> SongArtImage {
        let clamped = max(0, min(5, newRating))
        let nextStarred: Bool = clamped >= 4 ? true : ((clamped <= 2 || (rating ?? 0) >= 4) ? false : (starred ?? false))
        return SongArtImage(
            imageId: imageId, url: url, thumbUrl: thumbUrl, width: width, height: height,
            orientation: orientation, lyricSide: lyricSide, styleLabel: styleLabel,
            rating: clamped, defectTags: defectTags, tasteTags: tasteTags, starred: nextStarred, styleKey: styleKey, isCover: isCover, archived: archived,
            sourceSongId: sourceSongId, sourceSongTitle: sourceSongTitle, isAlbumAmbient: isAlbumAmbient,
            formLabel: formLabel, ideaCast: ideaCast, creationParams: creationParams
        )
    }

    func withDefects(_ newTags: [String], rating newRating: Int? = nil, archived newArchived: Bool? = nil) -> SongArtImage {
        withFeedback(tasteTags: tasteTags, defectTags: newTags, rating: newRating, archived: newArchived)
    }

    func withFeedback(
        tasteTags newTaste: [String],
        defectTags newDefects: [String],
        rating newRating: Int? = nil,
        archived newArchived: Bool? = nil
    ) -> SongArtImage {
        let effectiveRating = newRating.map { max(0, min(5, $0)) } ?? (rating ?? 0)
        let nextStarred: Bool = effectiveRating >= 4 ? true : ((effectiveRating <= 2 || (rating ?? 0) >= 4) ? false : (starred ?? false))
        return SongArtImage(
            imageId: imageId, url: url, thumbUrl: thumbUrl, width: width, height: height,
            orientation: orientation, lyricSide: lyricSide, styleLabel: styleLabel,
            rating: effectiveRating, defectTags: newDefects, tasteTags: newTaste, starred: nextStarred, styleKey: styleKey,
            isCover: (newArchived == true) ? false : isCover,
            archived: newArchived ?? archived,
            sourceSongId: sourceSongId, sourceSongTitle: sourceSongTitle, isAlbumAmbient: isAlbumAmbient,
            formLabel: formLabel, ideaCast: ideaCast, creationParams: creationParams
        )
    }

    enum CodingKeys: String, CodingKey {
        case imageId = "image_id"
        case url
        case thumbUrl = "thumb_url"
        case width, height, orientation
        case lyricSide = "lyric_side"
        case styleLabel = "style_label"
        case rating
        case defectTags = "defect_tags"
        case tasteTags = "taste_tags"
        case starred
        case styleKey = "style_key"
        case isCover = "is_cover"
        case archived
        case sourceSongId = "source_song_id"
        case sourceSongTitle = "source_song_title"
        case isAlbumAmbient = "is_album_ambient"
        case formLabel = "form_label"
        case ideaCast = "idea_cast"
        case creationParams = "creation_params"
    }
}

struct SongArtImagesResponse: Decodable, Sendable {
    let ok: Bool?
    let images: [SongArtImage]
    let albumAmbientPortrait: SongArtImage?
    let albumAmbientLandscape: SongArtImage?
    let coverImageId: Int?
    let landscapeCoverImageId: Int?
    let portraitCoverImageId: Int?
    let activeJobs: Int
    let recentError: String?
    let queue: [SongArtQueueItem]
    let archivedCount: Int

    enum CodingKeys: String, CodingKey {
        case ok, images
        case albumAmbientPortrait = "album_ambient_portrait"
        case albumAmbientLandscape = "album_ambient_landscape"
        case coverImageId = "cover_image_id"
        case landscapeCoverImageId = "landscape_cover_image_id"
        case portraitCoverImageId = "portrait_cover_image_id"
        case activeJobs = "active_jobs"
        case recentError = "recent_error"
        case queue
        case archivedCount = "archived_count"
    }

    init(ok: Bool? = true, images: [SongArtImage] = [],
         albumAmbientPortrait: SongArtImage? = nil, albumAmbientLandscape: SongArtImage? = nil,
         coverImageId: Int? = nil,
         landscapeCoverImageId: Int? = nil, portraitCoverImageId: Int? = nil, activeJobs: Int = 0,
         recentError: String? = nil, queue: [SongArtQueueItem] = [], archivedCount: Int = 0) {
        self.ok = ok
        self.images = images
        self.albumAmbientPortrait = albumAmbientPortrait
        self.albumAmbientLandscape = albumAmbientLandscape
        self.coverImageId = coverImageId
        self.landscapeCoverImageId = landscapeCoverImageId ?? coverImageId
        self.portraitCoverImageId = portraitCoverImageId
        self.activeJobs = activeJobs
        self.recentError = recentError
        self.queue = queue
        self.archivedCount = archivedCount
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try? c.decodeIfPresent(Bool.self, forKey: .ok)
        self.images = (try? c.decodeIfPresent([SongArtImage].self, forKey: .images)) ?? []
        self.albumAmbientPortrait = try? c.decodeIfPresent(SongArtImage.self, forKey: .albumAmbientPortrait)
        self.albumAmbientLandscape = try? c.decodeIfPresent(SongArtImage.self, forKey: .albumAmbientLandscape)
        let cov = try? c.decodeIfPresent(Int.self, forKey: .coverImageId)
        self.coverImageId = cov
        self.landscapeCoverImageId = (try? c.decodeIfPresent(Int.self, forKey: .landscapeCoverImageId)) ?? cov
        self.portraitCoverImageId = try? c.decodeIfPresent(Int.self, forKey: .portraitCoverImageId)
        self.activeJobs = (try? c.decodeIfPresent(Int.self, forKey: .activeJobs)) ?? 0
        self.recentError = try? c.decodeIfPresent(String.self, forKey: .recentError)
        self.queue = (try? c.decodeIfPresent([SongArtQueueItem].self, forKey: .queue)) ?? []
        self.archivedCount = (try? c.decodeIfPresent(Int.self, forKey: .archivedCount)) ?? 0
    }
}

struct SongArtStyleChoice: Identifiable, Equatable, Hashable, Sendable {
    let key: String
    let label: String
    var id: String { key }
}

struct SongArtFormRotation: Codable, Equatable, Hashable, Sendable {
    var enabled: Bool
    var pool: [String]
    var stars: [String]

    static let `default` = SongArtFormRotation(
        enabled: false,
        pool: ["cinema", "time", "detail", "shadow"],
        stars: ["cinema", "time"]
    )

    init(enabled: Bool = false, pool: [String] = ["cinema", "time", "detail", "shadow"], stars: [String] = ["cinema", "time"]) {
        self.enabled = enabled
        self.pool = pool
        self.stars = stars
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.enabled = (try? c.decodeIfPresent(Bool.self, forKey: .enabled)) ?? false
        self.pool = (try? c.decodeIfPresent([String].self, forKey: .pool)) ?? Self.default.pool
        self.stars = (try? c.decodeIfPresent([String].self, forKey: .stars)) ?? Self.default.stars
    }

    func sanitized() -> SongArtFormRotation {
        let validKeys = Set(SongArtFormOption.catalog.map(\.key))
        var cleanPool: [String] = []
        for k in pool where validKeys.contains(k) && k != "interpret" {
            if !cleanPool.contains(k) { cleanPool.append(k) }
        }
        if cleanPool.isEmpty {
            cleanPool = Self.default.pool
        }
        let poolSet = Set(cleanPool)
        var cleanStars: [String] = []
        for k in stars where poolSet.contains(k) {
            if !cleanStars.contains(k) { cleanStars.append(k) }
        }
        return SongArtFormRotation(enabled: enabled, pool: cleanPool, stars: cleanStars)
    }

    func toPayload() -> [String: Any] {
        let clean = sanitized()
        return ["enabled": clean.enabled, "pool": clean.pool, "stars": clean.stars]
    }
}

struct SongArtFormOption: Identifiable, Equatable, Hashable, Sendable {
    let key: String
    let title: String
    let subtitle: String
    var id: String { key }

    static let catalog: [SongArtFormOption] = [
        .init(key: "cinema", title: "电影一帧", subtitle: "一处动作，留下前因后果"),
        .init(key: "time", title: "时间叠影", subtitle: "同一处风景，两个时刻"),
        .init(key: "detail", title: "物件特写", subtitle: "从使用痕迹读出关系"),
        .init(key: "shadow", title: "光影剪影", subtitle: "让一束光、一道影讲故事"),
        .init(key: "classic", title: "经典插画", subtitle: "原来的选角、穿搭与人物构图"),
        .init(key: "place", title: "场景叙事", subtitle: "看见整个地方，再发现远处的人"),
        .init(key: "lyric", title: "歌词一幕", subtitle: "截下歌里那件事发生前后的一秒"),
        .init(key: "metaphor", title: "超现实意象", subtitle: "把歌里的情绪变成看得见的奇景"),
        .init(key: "rhythm", title: "光色节奏", subtitle: "把音色画成形状、色块与留白"),
        .init(key: "poster", title: "限色海报", subtitle: "用大色块与剪影抓住节奏"),
        .init(key: "gesture", title: "动画原画", subtitle: "用未收住的线条留住动作"),
        .init(key: "snapshot", title: "杂志抓拍", subtitle: "贴近一点，截住不经意的表情"),
        .init(key: "mv", title: "独立动画", subtitle: "让身边的世界跟着节奏变化")
    ]

    static func title(forKey key: String) -> String {
        catalog.first(where: { $0.key == key })?.title ?? "经典插画"
    }
}

struct SongArtFormSelection: Equatable, Hashable, Sendable {
    var artForm: String
    var formRotation: SongArtFormRotation

    enum Strategy: String, CaseIterable, Identifiable {
        case interpret
        case rotate
        case fixed

        var id: String { rawValue }
        var label: String {
            switch self {
            case .interpret: "随歌"
            case .rotate: "轮换"
            case .fixed: "指定"
            }
        }
    }

    var strategy: Strategy {
        if formRotation.enabled { return .rotate }
        if artForm == "interpret" { return .interpret }
        return .fixed
    }

    var displayLabel: String {
        switch strategy {
        case .rotate: return "轮换 · \(formRotation.pool.count) 种"
        case .interpret: return "随歌"
        case .fixed: return "指定 · \(SongArtFormOption.title(forKey: artForm))"
        }
    }

    static func from(settings: SongArtSettingsResponse?) -> SongArtFormSelection {
        SongArtFormSelection(
            artForm: settings?.artForm ?? "classic",
            formRotation: settings?.formRotation ?? .default
        )
    }

    func toPayload() -> [String: Any] {
        ["art_form": artForm, "form_rotation": formRotation.toPayload()]
    }
}

struct SongArtSettingsResponse: Decodable, Sendable {
    let subject: String
    let style: String
    let styleFixed: String
    let styleCatalog: [SongArtStyleChoice]
    let stylePool: [String]
    let favoriteStyles: [String]
    let castCatalog: SongArtCastCatalog?
    let autoFavorites: Bool
    let autoAll: Bool
    let autoAfter: Int
    let everywhere: Bool
    let keep: Bool
    let moment: Bool
    let albumReuse: Bool
    let cast: [String: [String]?]?
    let count: String?
    let favorites: [String]
    let drawCount: Int
    let defaultOutfit: String
    let storyMode: String
    let storyScenes: Int
    let artForm: String
    let formRotation: SongArtFormRotation

    enum CodingKeys: String, CodingKey {
        case subject, style
        case styleFixed = "style_fixed"
        case styleCatalog = "style_catalog"
        case stylePool = "style_pool"
        case favoriteStyles = "favorite_styles"
        case castCatalog = "cast_catalog"
        case autoFavorites = "auto_favorites"
        case autoAll = "auto_all"
        case autoAfter = "auto_after"
        case everywhere, keep, moment
        case albumReuse = "album_reuse"
        case cast, count, favorites
        case drawCount = "draw_count"
        case defaultOutfit = "default_outfit"
        case storyMode = "story_mode"
        case storyScenes = "story_scenes"
        case artForm = "art_form"
        case formRotation = "form_rotation"
    }

    init(
        subject: String = "song",
        style: String = "auto",
        styleFixed: String = "film",
        styleCatalog: [SongArtStyleChoice] = [],
        stylePool: [String] = [],
        favoriteStyles: [String] = [],
        castCatalog: SongArtCastCatalog? = nil,
        autoFavorites: Bool = true,
        autoAll: Bool = false,
        autoAfter: Int = 10,
        everywhere: Bool = true,
        keep: Bool = false,
        moment: Bool = false,
        albumReuse: Bool = false,
        cast: [String: [String]?]? = nil,
        count: String? = "auto",
        favorites: [String] = [],
        drawCount: Int = 1,
        defaultOutfit: String = "original",
        storyMode: String = "auto",
        storyScenes: Int = 6,
        artForm: String = "classic",
        formRotation: SongArtFormRotation = .default
    ) {
        self.subject = subject
        self.style = style
        self.styleFixed = styleFixed
        self.styleCatalog = styleCatalog
        self.stylePool = stylePool
        self.favoriteStyles = favoriteStyles
        self.castCatalog = castCatalog
        self.autoFavorites = autoFavorites
        self.autoAll = autoAll
        self.autoAfter = autoAfter
        self.everywhere = everywhere
        self.keep = keep
        self.moment = moment
        self.albumReuse = albumReuse
        self.cast = cast
        self.count = count
        self.favorites = favorites
        self.drawCount = drawCount
        self.defaultOutfit = defaultOutfit
        self.storyMode = storyMode
        self.storyScenes = storyScenes
        self.artForm = artForm
        self.formRotation = formRotation
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.subject = (try? c.decodeIfPresent(String.self, forKey: .subject)) ?? "song"
        self.style = (try? c.decodeIfPresent(String.self, forKey: .style)) ?? "auto"
        self.styleFixed = (try? c.decodeIfPresent(String.self, forKey: .styleFixed)) ?? "film"
        let pairs = (try? c.decodeIfPresent([[String]].self, forKey: .styleCatalog)) ?? []
        self.styleCatalog = pairs.compactMap { pair in
            guard pair.count >= 2 else { return nil }
            return SongArtStyleChoice(key: pair[0], label: pair[1])
        }
        self.stylePool = (try? c.decodeIfPresent([String].self, forKey: .stylePool)) ?? []
        self.favoriteStyles = (try? c.decodeIfPresent([String].self, forKey: .favoriteStyles)) ?? []
        self.castCatalog = try? c.decodeIfPresent(SongArtCastCatalog.self, forKey: .castCatalog)
        self.autoFavorites = (try? c.decodeIfPresent(Bool.self, forKey: .autoFavorites)) ?? true
        self.autoAll = (try? c.decodeIfPresent(Bool.self, forKey: .autoAll)) ?? false
        self.autoAfter = (try? c.decodeIfPresent(Int.self, forKey: .autoAfter)) ?? 10
        self.everywhere = (try? c.decodeIfPresent(Bool.self, forKey: .everywhere)) ?? true
        self.keep = (try? c.decodeIfPresent(Bool.self, forKey: .keep)) ?? false
        self.moment = (try? c.decodeIfPresent(Bool.self, forKey: .moment)) ?? false
        self.albumReuse = (try? c.decodeIfPresent(Bool.self, forKey: .albumReuse)) ?? false
        self.cast = try? c.decodeIfPresent([String: [String]?].self, forKey: .cast)
        self.count = (try? c.decodeIfPresent(String.self, forKey: .count)) ?? "auto"
        self.favorites = (try? c.decodeIfPresent([String].self, forKey: .favorites)) ?? []
        self.drawCount = (try? c.decodeIfPresent(Int.self, forKey: .drawCount)) ?? 1
        self.defaultOutfit = (try? c.decodeIfPresent(String.self, forKey: .defaultOutfit)) ?? "original"
        self.storyMode = (try? c.decodeIfPresent(String.self, forKey: .storyMode)) ?? "auto"
        self.storyScenes = (try? c.decodeIfPresent(Int.self, forKey: .storyScenes)) ?? 6
        self.artForm = (try? c.decodeIfPresent(String.self, forKey: .artForm)) ?? "classic"
        self.formRotation = (try? c.decodeIfPresent(SongArtFormRotation.self, forKey: .formRotation)) ?? .default
    }

    /// 严格对齐箱庭 `encodeArtIntent` 与后端 `apply_batch_draw_intent` + `music_art_forms.resolve` 契约的完整快照。
    func encodeBatchIntent(
        subjectOverride: String? = nil,
        castOverride: [String: [String]?]? = nil,
        castCountOverride: String? = nil,
        styleOverride: String? = nil,
        styleFixedOverride: String? = nil,
        stylePoolOverride: [String]? = nil,
        momentOverride: Bool? = nil,
        artFormOverride: String? = nil,
        formRotationOverride: SongArtFormRotation? = nil
    ) -> [String: Any] {
        let validSubjects: Set<String> = ["song", "character", "scenery", "nijika_cast", "mix", "cast"]
        let validCounts: Set<String> = ["auto", "all", "pick", "few"]
        let validStyles: Set<String> = ["auto", "preset", "rotate", "limited"]
        let validForms: Set<String> = Set(SongArtFormOption.catalog.map(\.key)).union(["interpret", "classic"])
        let catalogKeys = (styleCatalog.isEmpty ? SongArtStyleFamily.allDefaultCatalog : styleCatalog).map(\.key)
        let validStyleKeys = Set(catalogKeys)
            .union(SongArtStyleFamily.allDefaultCatalog.map(\.key))
            .union(SongArtStyleFamily.legacyStyleCatalog.map(\.key))

        let resolvedCast = castOverride ?? cast ?? [:]
        var encodedCast: [String: Any] = [:]
        for (team, names) in resolvedCast {
            let trimmedTeam = team.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !trimmedTeam.isEmpty else { continue }
            if let names {
                var dedup: [String] = []
                for n in names {
                    let clean = n.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !clean.isEmpty && !dedup.contains(clean) { dedup.append(clean) }
                }
                if !dedup.isEmpty {
                    encodedCast[trimmedTeam] = dedup
                }
            } else {
                encodedCast[trimmedTeam] = NSNull()
            }
        }

        let rawSubject = subjectOverride ?? subject
        var resolvedSubject = validSubjects.contains(rawSubject) ? rawSubject : "song"
        if resolvedSubject == "cast" && encodedCast.isEmpty {
            resolvedSubject = "song"
        }

        let rawCount = castCountOverride ?? count ?? "auto"
        let resolvedCount = validCounts.contains(rawCount) ? rawCount : "auto"

        let rawStyle = styleOverride ?? style
        let resolvedStyle = validStyles.contains(rawStyle) ? rawStyle : "auto"

        let rawFixed = styleFixedOverride ?? styleFixed
        let resolvedFixed = validStyleKeys.contains(rawFixed) ? rawFixed : "film"

        let candidatePool = (stylePoolOverride?.isEmpty == false ? stylePoolOverride! : stylePool)
        var resolvedPool: [String] = []
        for k in candidatePool where validStyleKeys.contains(k) {
            if !resolvedPool.contains(k) { resolvedPool.append(k) }
        }
        if resolvedPool.isEmpty {
            resolvedPool = catalogKeys.isEmpty ? SongArtStyleFamily.allDefaultCatalog.map(\.key) : catalogKeys
        }

        let rawForm = artFormOverride ?? artForm
        let resolvedForm = validForms.contains(rawForm) ? rawForm : "classic"
        let resolvedRotation = (formRotationOverride ?? formRotation).sanitized()

        return [
            "subject": resolvedSubject,
            "cast": encodedCast,
            "cast_count": resolvedCount,
            "style": resolvedStyle,
            "style_fixed": resolvedFixed,
            "style_pool": resolvedPool,
            "moment": momentOverride ?? moment,
            "art_form": resolvedForm,
            "form_rotation": resolvedRotation.toPayload()
        ]
    }
}

struct SongArtDrawResponse: Decodable, Sendable {
    let ok: Bool?
    let mode: String?
    let reason: String?
    let error: String?
    let started: Int?
}

struct SongArtRepairResponse: Decodable, Sendable {
    let ok: Bool?
    let mode: String?
    let songId: String?
    let variant: String?
    let repairOf: Int?
    let orientation: String?
    let error: String?

    enum CodingKeys: String, CodingKey {
        case ok, mode, variant, orientation, error
        case songId = "song_id"
        case repairOf = "repair_of"
    }
}

struct SongArtRepairTarget: Identifiable, Equatable, Sendable {
    let imageId: Int
    let songId: String
    let title: String
    let styleLabel: String?
    let imagePath: String
    let isPortrait: Bool
    let styleKey: String?

    var id: Int { imageId }

    init(imageId: Int, songId: String, title: String, styleLabel: String?, imagePath: String, isPortrait: Bool, styleKey: String? = nil) {
        self.imageId = imageId
        self.songId = songId
        self.title = title
        self.styleLabel = styleLabel
        self.imagePath = imagePath
        self.isPortrait = isPortrait
        self.styleKey = styleKey
    }
}

struct SongArtRepairChip: Identifiable, Equatable, Sendable {
    let label: String
    let prompt: String
    var id: String { label }

    static let presets: [SongArtRepairChip] = [
        .init(label: "多余手/臂", prompt: "删掉多余的手或手臂，只留正常两只手"),
        .init(label: "手指畸形", prompt: "修补手指数量和姿态，保持五指自然清晰"),
        .init(label: "穿模遮挡", prompt: "修补手臂或裙腿与家具栏杆的穿模遮挡"),
        .init(label: "脖子/五官", prompt: "把头颈朝向和五官修自然，不硬拧脖子"),
        .init(label: "头大/比例", prompt: "把头身比例修匀称自然，头小窄肩不显头大")
    ]

    /// 判断当前输入是否已包含该修补短语
    static func containsChip(_ chip: SongArtRepairChip, in text: String) -> Bool {
        text.contains(chip.prompt)
    }

    /// 追加芯片短语到用户输入末尾（去重，绝不覆写已有内容）
    static func appendChip(_ chip: SongArtRepairChip, to text: String) -> String {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty { return chip.prompt }
        if trimmed.contains(chip.prompt) { return trimmed }
        let sep = (trimmed.hasSuffix("；") || trimmed.hasSuffix("。") || trimmed.hasSuffix(";")) ? "" : "；"
        return trimmed + sep + chip.prompt
    }

    /// 切换芯片：未包含则追加，已包含则精准移除该片段并保留其余用户输入
    static func toggleChip(_ chip: SongArtRepairChip, in text: String) -> String {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.contains(chip.prompt) else {
            return appendChip(chip, to: trimmed)
        }
        let segments = trimmed
            .components(separatedBy: CharacterSet(charactersIn: "；;"))
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty && $0 != chip.prompt }
        return segments.joined(separator: "；")
    }
}

struct SongArtGalleryItem: Decodable, Identifiable, Equatable, Sendable {
    let imageId: Int
    let songId: String
    let title: String
    let artist: String
    let album: String
    let url: String
    let thumbUrl: String?
    let width: Int?
    let height: Int?
    let styleLabel: String?
    let formLabel: String?
    let creationParams: [SongArtCreationParam]
    let starred: Bool
    let orientation: String?
    let songImageCount: Int?
    let styleKey: String?
    let archived: Bool?
    let isCover: Bool?
    let albumId: String?
    let rating: Int?
    let defectTags: [String]
    let tasteTags: [String]

    var id: Int { imageId }
    var isPortrait: Bool {
        if let o = orientation?.lowercased(), !o.isEmpty {
            return o == "portrait"
        }
        guard let w = width, let h = height, w > 0, h > 0 else { return false }
        return h > w
    }

    var asSongArtImage: SongArtImage {
        SongArtImage(
            imageId: imageId, url: url, thumbUrl: thumbUrl, width: width, height: height,
            orientation: orientation ?? (isPortrait ? "portrait" : "landscape"),
            styleLabel: styleLabel, rating: rating, defectTags: defectTags, tasteTags: tasteTags, starred: starred,
            styleKey: styleKey, isCover: isCover, archived: archived,
            formLabel: formLabel, creationParams: creationParams
        )
    }

    func withRating(_ newRating: Int) -> SongArtGalleryItem {
        let clamped = max(0, min(5, newRating))
        let nextStarred: Bool = clamped >= 4 ? true : ((clamped <= 2 || (rating ?? 0) >= 4) ? false : starred)
        return SongArtGalleryItem(
            imageId: imageId, songId: songId, title: title, artist: artist, album: album,
            url: url, thumbUrl: thumbUrl, width: width, height: height,
            styleLabel: styleLabel, formLabel: formLabel, creationParams: creationParams,
            starred: nextStarred, orientation: orientation,
            songImageCount: songImageCount, styleKey: styleKey, archived: archived,
            isCover: isCover, albumId: albumId, rating: clamped, defectTags: defectTags, tasteTags: tasteTags
        )
    }

    func withDefects(_ newTags: [String], rating newRating: Int? = nil, archived newArchived: Bool? = nil) -> SongArtGalleryItem {
        withFeedback(tasteTags: tasteTags, defectTags: newTags, rating: newRating, archived: newArchived)
    }

    func withFeedback(
        tasteTags newTaste: [String],
        defectTags newDefects: [String],
        rating newRating: Int? = nil,
        archived newArchived: Bool? = nil
    ) -> SongArtGalleryItem {
        let effectiveRating = newRating.map { max(0, min(5, $0)) } ?? (rating ?? 0)
        let nextStarred: Bool = effectiveRating >= 4 ? true : ((effectiveRating <= 2 || (rating ?? 0) >= 4) ? false : starred)
        return SongArtGalleryItem(
            imageId: imageId, songId: songId, title: title, artist: artist, album: album,
            url: url, thumbUrl: thumbUrl, width: width, height: height,
            styleLabel: styleLabel, formLabel: formLabel, creationParams: creationParams,
            starred: nextStarred, orientation: orientation,
            songImageCount: songImageCount, styleKey: styleKey, archived: newArchived ?? archived,
            isCover: (newArchived == true) ? false : isCover, albumId: albumId, rating: effectiveRating,
            defectTags: newDefects, tasteTags: newTaste
        )
    }

    func withArchived(_ newArchived: Bool) -> SongArtGalleryItem {
        SongArtGalleryItem(
            imageId: imageId, songId: songId, title: title, artist: artist, album: album,
            url: url, thumbUrl: thumbUrl, width: width, height: height,
            styleLabel: styleLabel, formLabel: formLabel, creationParams: creationParams,
            starred: starred, orientation: orientation,
            songImageCount: songImageCount, styleKey: styleKey, archived: newArchived,
            isCover: newArchived ? false : isCover, albumId: albumId, rating: rating, defectTags: defectTags, tasteTags: tasteTags
        )
    }

    func withCoverFlag(_ newIsCover: Bool) -> SongArtGalleryItem {
        SongArtGalleryItem(
            imageId: imageId, songId: songId, title: title, artist: artist, album: album,
            url: url, thumbUrl: thumbUrl, width: width, height: height,
            styleLabel: styleLabel, formLabel: formLabel, creationParams: creationParams,
            starred: starred, orientation: orientation,
            songImageCount: songImageCount, styleKey: styleKey, archived: archived,
            isCover: newIsCover, albumId: albumId, rating: rating, defectTags: defectTags, tasteTags: tasteTags
        )
    }

    enum CodingKeys: String, CodingKey {
        case imageId = "image_id"
        case songId = "song_id"
        case title, artist, album, url
        case thumbUrl = "thumb_url"
        case width, height
        case styleLabel = "style_label"
        case formLabel = "form_label"
        case creationParams = "creation_params"
        case starred, orientation
        case songImageCount = "song_image_count"
        case styleKey = "style_key"
        case archived
        case isCover = "is_cover"
        case albumId = "album_id"
        case rating
        case defectTags = "defect_tags"
        case tasteTags = "taste_tags"
    }

    init(imageId: Int, songId: String, title: String, artist: String, album: String = "",
         url: String, thumbUrl: String? = nil, width: Int? = nil, height: Int? = nil,
         styleLabel: String? = nil, formLabel: String? = nil, creationParams: [SongArtCreationParam] = [],
         starred: Bool = false, orientation: String? = nil,
         songImageCount: Int? = nil, styleKey: String? = nil, archived: Bool? = nil,
         isCover: Bool? = nil, albumId: String? = nil, rating: Int? = nil, defectTags: [String] = [],
         tasteTags: [String] = []) {
        self.imageId = imageId
        self.songId = songId
        self.title = title
        self.artist = artist
        self.album = album
        self.url = url
        self.thumbUrl = thumbUrl
        self.width = width
        self.height = height
        self.styleLabel = styleLabel
        self.formLabel = formLabel
        self.creationParams = creationParams
        self.starred = starred
        self.orientation = orientation
        self.songImageCount = songImageCount
        self.styleKey = styleKey
        self.archived = archived
        self.isCover = isCover
        self.albumId = albumId
        self.rating = rating
        self.defectTags = defectTags
        self.tasteTags = tasteTags
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.imageId = (try? c.decodeIfPresent(Int.self, forKey: .imageId)) ?? 0
        self.songId = (try? c.decodeIfPresent(String.self, forKey: .songId)) ?? ""
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.artist = (try? c.decodeIfPresent(String.self, forKey: .artist)) ?? ""
        self.album = (try? c.decodeIfPresent(String.self, forKey: .album)) ?? ""
        self.url = (try? c.decodeIfPresent(String.self, forKey: .url)) ?? ""
        self.thumbUrl = try? c.decodeIfPresent(String.self, forKey: .thumbUrl)
        self.width = try? c.decodeIfPresent(Int.self, forKey: .width)
        self.height = try? c.decodeIfPresent(Int.self, forKey: .height)
        self.styleLabel = try? c.decodeIfPresent(String.self, forKey: .styleLabel)
        self.formLabel = try? c.decodeIfPresent(String.self, forKey: .formLabel)
        self.creationParams = (try? c.decodeIfPresent([SongArtCreationParam].self, forKey: .creationParams)) ?? []
        self.starred = (try? c.decodeIfPresent(Bool.self, forKey: .starred)) ?? false
        self.orientation = try? c.decodeIfPresent(String.self, forKey: .orientation)
        self.songImageCount = try? c.decodeIfPresent(Int.self, forKey: .songImageCount)
        self.styleKey = try? c.decodeIfPresent(String.self, forKey: .styleKey)
        self.archived = try? c.decodeIfPresent(Bool.self, forKey: .archived)
        self.isCover = try? c.decodeIfPresent(Bool.self, forKey: .isCover)
        self.albumId = try? c.decodeIfPresent(String.self, forKey: .albumId)
        self.rating = try? c.decodeIfPresent(Int.self, forKey: .rating)
        self.defectTags = (try? c.decodeIfPresent([String].self, forKey: .defectTags)) ?? []
        self.tasteTags = (try? c.decodeIfPresent([String].self, forKey: .tasteTags)) ?? []
    }
}

enum SongArtTasteTag: String, CaseIterable, Identifiable, Sendable {
    // 正向感觉（7 枚，与后端 POSITIVE_TASTE_TAGS 严格一致）
    case styleGreat = "画风绝"
    case outfitCute = "穿搭可爱"
    case footwearHit = "鞋袜戳"
    case feetNice = "脚好看"
    case chemistryGood = "关系性好"
    case moodOnPoint = "情绪到位"
    case lightGreat = "光影氛围佳"
    // 负向避雷（6 枚，与后端 NEGATIVE_TASTE_TAGS 严格一致）
    case headBig = "头显大"
    case notCuteEnough = "不够可爱"
    case styleGreasy = "画风油腻"
    case offModel = "不像角色"
    case tooClingy = "太腻太贴"
    case footwearOff = "鞋袜违和"

    var id: String { rawValue }
    var label: String { rawValue }

    var isPositive: Bool {
        switch self {
        case .styleGreat, .outfitCute, .footwearHit, .feetNice, .chemistryGood, .moodOnPoint, .lightGreat:
            return true
        case .headBig, .notCuteEnough, .styleGreasy, .offModel, .tooClingy, .footwearOff:
            return false
        }
    }

    static var positiveTags: [SongArtTasteTag] { allCases.filter(\.isPositive) }
    static var negativeTags: [SongArtTasteTag] { allCases.filter { !$0.isPositive } }

    static func normalized(_ raw: [String]) -> [String] {
        let picked = Set(raw.map { $0.trimmingCharacters(in: .whitespacesAndNewlines) })
        return allCases.map(\.rawValue).filter { picked.contains($0) }
    }
}

struct SongArtTasteResponse: Decodable, Sendable {
    let ok: Bool?
    let error: String?
    let imageId: Int?
    let tasteTags: [String]
    let defectTags: [String]
    let rating: Int?

    enum CodingKeys: String, CodingKey {
        case ok, error
        case imageId = "image_id"
        case tasteTags = "taste_tags"
        case defectTags = "defect_tags"
        case rating
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try? c.decodeIfPresent(Bool.self, forKey: .ok)
        self.error = try? c.decodeIfPresent(String.self, forKey: .error)
        self.imageId = try? c.decodeIfPresent(Int.self, forKey: .imageId)
        self.tasteTags = (try? c.decodeIfPresent([String].self, forKey: .tasteTags)) ?? []
        self.defectTags = (try? c.decodeIfPresent([String].self, forKey: .defectTags)) ?? []
        self.rating = try? c.decodeIfPresent(Int.self, forKey: .rating)
    }
}

struct SongArtTasteDNA: Decodable, Equatable, Sendable {
    var enabled: Bool
    var summary: String
    var userNote: String
    var autoEvolve: Bool
    var analyzedAt: String
    var analyzedCount: Int
    var sampleIds: [Int]
    var source: String

    var sourceLabel: String {
        switch source {
        case "vision": "看实图归纳"
        case "manual": "已手动编辑"
        default: "默认种子"
        }
    }

    static let seedDefault = SongArtTasteDNA(
        enabled: true,
        summary: "光色与氛围：偏好通透干净的纸本手绘质感、冷暖局部光与生活抓拍呼吸感，雨夜/雪景也保持面部清澈不暗沉。\n穿搭与互动：偏好精致可爱的日系少女日常穿搭与自然最优鞋袜，双人画面以留有空气距离的鲜活日常照应为主。\n近期避雷：避免大头比例、油腻商业塑料高光、僵硬复杂动作及硬凑违和鞋袜。",
        userNote: "",
        autoEvolve: true,
        analyzedAt: "",
        analyzedCount: 0,
        sampleIds: [],
        source: "seed"
    )

    enum CodingKeys: String, CodingKey {
        case enabled, summary, source
        case userNote = "user_note"
        case autoEvolve = "auto_evolve"
        case analyzedAt = "analyzed_at"
        case analyzedCount = "analyzed_count"
        case sampleIds = "sample_ids"
    }

    init(
        enabled: Bool = true,
        summary: String = "",
        userNote: String = "",
        autoEvolve: Bool = true,
        analyzedAt: String = "",
        analyzedCount: Int = 0,
        sampleIds: [Int] = [],
        source: String = "seed"
    ) {
        self.enabled = enabled
        self.summary = summary
        self.userNote = userNote
        self.autoEvolve = autoEvolve
        self.analyzedAt = analyzedAt
        self.analyzedCount = analyzedCount
        self.sampleIds = sampleIds
        self.source = source
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.enabled = (try? c.decodeIfPresent(Bool.self, forKey: .enabled)) ?? true
        self.summary = (try? c.decodeIfPresent(String.self, forKey: .summary)) ?? ""
        self.userNote = (try? c.decodeIfPresent(String.self, forKey: .userNote)) ?? ""
        self.autoEvolve = (try? c.decodeIfPresent(Bool.self, forKey: .autoEvolve)) ?? true
        self.analyzedAt = (try? c.decodeIfPresent(String.self, forKey: .analyzedAt)) ?? ""
        self.analyzedCount = (try? c.decodeIfPresent(Int.self, forKey: .analyzedCount)) ?? 0
        self.sampleIds = (try? c.decodeIfPresent([Int].self, forKey: .sampleIds)) ?? []
        self.source = (try? c.decodeIfPresent(String.self, forKey: .source)) ?? "seed"
    }
}

struct SongArtTasteDNAResponse: Decodable, Sendable {
    let ok: Bool?
    let error: String?
    let dna: SongArtTasteDNA?
    let ratedCount: Int?

    enum CodingKeys: String, CodingKey {
        case ok, error, dna
        case ratedCount = "rated_count"
    }
}

struct SongArtTasteDNAAnalyzeResponse: Decodable, Sendable {
    let ok: Bool?
    let error: String?
    let dna: SongArtTasteDNA?
    let seenImages: Int?

    enum CodingKeys: String, CodingKey {
        case ok, error, dna
        case seenImages = "seen_images"
    }
}

// MARK: - Free Visual Parameters & Cloud Presets

struct SongArtVisualPresetParams: Codable, Equatable, Hashable, Sendable {
    var outfit: String
    var socks: String
    var shoes: String
    var proportion: String
    var framing: String
    var angle: String
    var focus: String
    var refMode: String

    enum CodingKeys: String, CodingKey {
        case outfit, socks, shoes, proportion, framing, angle, focus
        case refMode = "ref_mode"
    }

    static let allAuto = SongArtVisualPresetParams(
        outfit: "auto", socks: "auto", shoes: "auto",
        proportion: "auto", framing: "auto", angle: "auto", focus: "auto",
        refMode: "auto"
    )

    var isAllAuto: Bool {
        self == .allAuto
    }

    init(
        outfit: String = "auto",
        socks: String = "auto",
        shoes: String = "auto",
        proportion: String = "auto",
        framing: String = "auto",
        angle: String = "auto",
        focus: String = "auto",
        refMode: String = "auto"
    ) {
        self.outfit = outfit
        self.socks = socks
        self.shoes = shoes
        self.proportion = proportion
        self.framing = framing
        self.angle = angle
        self.focus = focus
        self.refMode = refMode
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.outfit = (try? c.decodeIfPresent(String.self, forKey: .outfit)) ?? "auto"
        self.socks = (try? c.decodeIfPresent(String.self, forKey: .socks)) ?? "auto"
        self.shoes = (try? c.decodeIfPresent(String.self, forKey: .shoes)) ?? "auto"
        self.proportion = (try? c.decodeIfPresent(String.self, forKey: .proportion)) ?? "auto"
        self.framing = (try? c.decodeIfPresent(String.self, forKey: .framing)) ?? "auto"
        self.angle = (try? c.decodeIfPresent(String.self, forKey: .angle)) ?? "auto"
        self.focus = (try? c.decodeIfPresent(String.self, forKey: .focus)) ?? "auto"
        self.refMode = (try? c.decodeIfPresent(String.self, forKey: .refMode)) ?? "auto"
    }

    func value(for key: String) -> String {
        switch key {
        case "outfit": outfit
        case "socks": socks
        case "shoes": shoes
        case "proportion": proportion
        case "framing": framing
        case "angle": angle
        case "focus": focus
        case "ref_mode": refMode
        default: "auto"
        }
    }

    mutating func setValue(_ val: String, for key: String) {
        switch key {
        case "outfit": outfit = val
        case "socks": socks = val
        case "shoes": shoes = val
        case "proportion": proportion = val
        case "framing": framing = val
        case "angle": angle = val
        case "focus": focus = val
        case "ref_mode": refMode = val
        default: break
        }
    }

    func toPayload() -> [String: String] {
        [
            "outfit": outfit,
            "socks": socks,
            "shoes": shoes,
            "proportion": proportion,
            "framing": framing,
            "angle": angle,
            "focus": focus,
            "ref_mode": refMode
        ]
    }
}

struct SongArtVisualPresetOption: Decodable, Identifiable, Equatable, Hashable, Sendable {
    let key: String
    let label: String
    var id: String { key }
}

struct SongArtVisualPresetDimension: Decodable, Identifiable, Equatable, Hashable, Sendable {
    let key: String
    let label: String
    let options: [SongArtVisualPresetOption]
    var id: String { key }
}

struct SongArtVisualPresetItem: Decodable, Identifiable, Equatable, Hashable, Sendable {
    let id: String
    let name: String
    let builtin: Bool
    let params: SongArtVisualPresetParams

    init(id: String, name: String, builtin: Bool = false, params: SongArtVisualPresetParams = .allAuto) {
        self.id = id
        self.name = name
        self.builtin = builtin
        self.params = params
    }

    enum CodingKeys: String, CodingKey { case id, name, builtin, params }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? ""
        self.name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? ""
        self.builtin = (try? c.decodeIfPresent(Bool.self, forKey: .builtin)) ?? false
        self.params = (try? c.decodeIfPresent(SongArtVisualPresetParams.self, forKey: .params)) ?? .allAuto
    }
}

struct SongArtVisualPresetsState: Decodable, Equatable, Sendable {
    var activeId: String
    var draft: SongArtVisualPresetParams
    var basedOn: String
    var custom: [SongArtVisualPresetItem]

    enum CodingKeys: String, CodingKey {
        case activeId = "active_id"
        case basedOn = "based_on"
        case draft, custom
    }

    init(
        activeId: String = "preset_auto",
        draft: SongArtVisualPresetParams = .allAuto,
        basedOn: String = "",
        custom: [SongArtVisualPresetItem] = []
    ) {
        self.activeId = activeId
        self.draft = draft
        self.basedOn = basedOn
        self.custom = custom
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.activeId = (try? c.decodeIfPresent(String.self, forKey: .activeId)) ?? "preset_auto"
        self.draft = (try? c.decodeIfPresent(SongArtVisualPresetParams.self, forKey: .draft)) ?? .allAuto
        self.basedOn = (try? c.decodeIfPresent(String.self, forKey: .basedOn)) ?? ""
        self.custom = (try? c.decodeIfPresent([SongArtVisualPresetItem].self, forKey: .custom)) ?? []
    }
}

struct SongArtVisualPresetsResponse: Decodable, Equatable, Sendable {
    let ok: Bool?
    let error: String?
    let catalog: [SongArtVisualPresetDimension]
    let builtins: [SongArtVisualPresetItem]
    let state: SongArtVisualPresetsState
    let effectiveParams: SongArtVisualPresetParams
    let effectiveNote: String
    let activeName: String
    let summary: String

    enum CodingKeys: String, CodingKey {
        case ok, error, catalog, builtins, state, summary
        case effectiveParams = "effective_params"
        case effectiveNote = "effective_note"
        case activeName = "active_name"
    }

    init(
        ok: Bool? = true,
        error: String? = nil,
        catalog: [SongArtVisualPresetDimension] = Self.defaultCatalog,
        builtins: [SongArtVisualPresetItem] = Self.defaultBuiltins,
        state: SongArtVisualPresetsState = SongArtVisualPresetsState(),
        effectiveParams: SongArtVisualPresetParams = .allAuto,
        effectiveNote: String = "",
        activeName: String = "默认自动",
        summary: String = "默认自动"
    ) {
        self.ok = ok
        self.error = error
        self.catalog = catalog.isEmpty ? Self.defaultCatalog : catalog
        self.builtins = builtins.isEmpty ? Self.defaultBuiltins : builtins
        self.state = state
        self.effectiveParams = effectiveParams
        self.effectiveNote = effectiveNote
        self.activeName = activeName
        self.summary = summary
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try? c.decodeIfPresent(Bool.self, forKey: .ok)
        self.error = try? c.decodeIfPresent(String.self, forKey: .error)
        let cat = (try? c.decodeIfPresent([SongArtVisualPresetDimension].self, forKey: .catalog)) ?? []
        self.catalog = cat.isEmpty ? Self.defaultCatalog : cat
        let blt = (try? c.decodeIfPresent([SongArtVisualPresetItem].self, forKey: .builtins)) ?? []
        self.builtins = blt.isEmpty ? Self.defaultBuiltins : blt
        self.state = (try? c.decodeIfPresent(SongArtVisualPresetsState.self, forKey: .state)) ?? SongArtVisualPresetsState()
        self.effectiveParams = (try? c.decodeIfPresent(SongArtVisualPresetParams.self, forKey: .effectiveParams)) ?? .allAuto
        self.effectiveNote = (try? c.decodeIfPresent(String.self, forKey: .effectiveNote)) ?? ""
        self.activeName = (try? c.decodeIfPresent(String.self, forKey: .activeName)) ?? "默认自动"
        self.summary = (try? c.decodeIfPresent(String.self, forKey: .summary)) ?? "默认自动"
    }

    static let defaultCatalog: [SongArtVisualPresetDimension] = [
        .init(key: "outfit", label: "服装", options: [
            .init(key: "auto", label: "自动"), .init(key: "original", label: "原版立绘"),
            .init(key: "casual", label: "日常私服"), .init(key: "sailor", label: "水手服/制服"),
            .init(key: "classic_dress", label: "轻古典洋装"), .init(key: "knit_skirt", label: "针织百褶裙"),
            .init(key: "lounge", label: "居家睡裙"), .init(key: "yukata", label: "素雅和服/浴衣"),
            .init(key: "winter_coat", label: "冬日大衣"), .init(key: "stage", label: "演出舞台")
        ]),
        .init(key: "socks", label: "袜子", options: [
            .init(key: "auto", label: "自动最优"), .init(key: "frill_short", label: "白花边短袜"),
            .init(key: "white_crew", label: "白中筒袜"), .init(key: "overknee", label: "白色过膝袜"),
            .init(key: "black_tights", label: "深色连裤袜"), .init(key: "loose_socks", label: "堆堆短袜"),
            .init(key: "barefoot", label: "裸足不穿袜")
        ]),
        .init(key: "shoes", label: "鞋子", options: [
            .init(key: "auto", label: "自动最优"), .init(key: "mary_jane", label: "玛丽珍鞋"),
            .init(key: "loafer", label: "乐福鞋"), .init(key: "sneakers", label: "轻盈球鞋"),
            .init(key: "short_boots", label: "精致短靴"), .init(key: "plush_slippers", label: "毛绒拖鞋"),
            .init(key: "barefoot", label: "洁净赤足")
        ]),
        .init(key: "proportion", label: "头身比", options: [
            .init(key: "auto", label: "自动（约6头身）"), .init(key: "petite_55", label: "娇小 5.5 头身"),
            .init(key: "balanced_60", label: "匀称 6 头身"), .init(key: "slender_65", label: "修长 6.5 头身")
        ]),
        .init(key: "framing", label: "景别/全身", options: [
            .init(key: "auto", label: "自动交替"), .init(key: "full_body", label: "完整全身"),
            .init(key: "seated_full", label: "坐姿全身"), .init(key: "three_quarter", label: "七分身中景"),
            .init(key: "half_body", label: "暖光半身"), .init(key: "closeup", label: "神情特写")
        ]),
        .init(key: "angle", label: "视角", options: [
            .init(key: "auto", label: "自动"), .init(key: "eye_level", label: "平视"),
            .init(key: "high_angle", label: "微俯拍"), .init(key: "low_angle", label: "微仰拍"),
            .init(key: "side_profile", label: "侧面构图"), .init(key: "over_shoulder", label: "轻回眸")
        ]),
        .init(key: "focus", label: "聚焦重点", options: [
            .init(key: "auto", label: "自动"), .init(key: "face_eyes", label: "神情眼神"),
            .init(key: "outfit_detail", label: "穿搭细节"), .init(key: "feet_shoes", label: "鞋袜足部"),
            .init(key: "interaction", label: "双人互动"), .init(key: "atmosphere", label: "空间光影")
        ]),
        .init(key: "ref_mode", label: "参考图", options: [
            .init(key: "auto", label: "智能弱参考"), .init(key: "none", label: "不挂参考图"),
            .init(key: "high", label: "全身强还原")
        ])
    ]

    static let defaultBuiltins: [SongArtVisualPresetItem] = [
        .init(id: "preset_auto", name: "默认自动", builtin: true, params: .allAuto),
        .init(id: "preset_casual_mj", name: "私服全身 · 花边袜玛丽珍", builtin: true, params: .init(
            outfit: "casual", socks: "frill_short", shoes: "mary_jane",
            proportion: "balanced_60", framing: "full_body", angle: "eye_level", focus: "outfit_detail"
        )),
        .init(id: "preset_lounge_bare", name: "居家赤足 · 暖光坐姿", builtin: true, params: .init(
            outfit: "lounge", socks: "barefoot", shoes: "barefoot",
            proportion: "balanced_60", framing: "seated_full", angle: "high_angle", focus: "feet_shoes"
        )),
        .init(id: "preset_classic_tights", name: "轻古典洋装 · 深色连裤袜", builtin: true, params: .init(
            outfit: "classic_dress", socks: "black_tights", shoes: "mary_jane",
            proportion: "slender_65", framing: "full_body", angle: "eye_level", focus: "atmosphere"
        )),
        .init(id: "preset_closeup_mood", name: "暖光半身 · 眼神情绪", builtin: true, params: .init(
            outfit: "auto", socks: "auto", shoes: "auto",
            proportion: "auto", framing: "half_body", angle: "over_shoulder", focus: "face_eyes"
        ))
    ]

    static func summaryFor(params: SongArtVisualPresetParams, activeName: String = "", catalog: [SongArtVisualPresetDimension] = defaultCatalog) -> String {
        if !activeName.isEmpty && activeName != "默认自动" { return activeName }
        let labels: [String] = catalog.compactMap { dim in
            let v = params.value(for: dim.key)
            guard v != "auto" else { return nil }
            return dim.options.first(where: { $0.key == v })?.label
        }
        if labels.isEmpty { return "默认自动" }
        if labels.count <= 3 { return labels.joined(separator: " · ") }
        return labels.prefix(3).joined(separator: " · ") + " +\(labels.count - 3)"
    }
}

enum SongArtDefectTag: String, CaseIterable, Identifiable, Sendable {
    case hands = "手/多指"
    case headRatio = "大头/比例"
    case limbTwist = "肢体错位"
    case faceOff = "脸/不像"
    case perspective = "透视崩坏"
    case propClip = "道具穿模"
    case crowdMerge = "多人粘连"

    var id: String { rawValue }
    var label: String { rawValue }
}

struct SongArtDefectsResponse: Decodable, Sendable {
    let ok: Bool?
    let error: String?
    let imageId: Int?
    let defectTags: [String]
    let rating: Int?
    let archived: Bool?

    enum CodingKeys: String, CodingKey {
        case ok, error
        case imageId = "image_id"
        case defectTags = "defect_tags"
        case rating, archived
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try? c.decodeIfPresent(Bool.self, forKey: .ok)
        self.error = try? c.decodeIfPresent(String.self, forKey: .error)
        self.imageId = try? c.decodeIfPresent(Int.self, forKey: .imageId)
        self.defectTags = (try? c.decodeIfPresent([String].self, forKey: .defectTags)) ?? []
        self.rating = try? c.decodeIfPresent(Int.self, forKey: .rating)
        self.archived = try? c.decodeIfPresent(Bool.self, forKey: .archived)
    }
}

struct SongArtGalleryResponse: Decodable, Sendable {
    let items: [SongArtGalleryItem]
    let total: Int?
    let nextOffset: Int?
    let facets: SongArtGalleryFacets?

    enum CodingKeys: String, CodingKey {
        case items, total
        case nextOffset = "next_offset"
        case facets
    }

    init(items: [SongArtGalleryItem] = [], total: Int? = nil, nextOffset: Int? = nil, facets: SongArtGalleryFacets? = nil) {
        self.items = items
        self.total = total
        self.nextOffset = nextOffset
        self.facets = facets
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.items = (try? c.decodeIfPresent([SongArtGalleryItem].self, forKey: .items)) ?? []
        self.total = try? c.decodeIfPresent(Int.self, forKey: .total)
        self.nextOffset = try? c.decodeIfPresent(Int.self, forKey: .nextOffset)
        self.facets = try? c.decodeIfPresent(SongArtGalleryFacets.self, forKey: .facets)
    }
}

struct SimilarSongsResponse: Decodable, Sendable {
    let songs: [Song]
}

// MARK: - Modular Home Preferences (User-Customizable Layout)

enum HomeModuleKind: String, Codable, CaseIterable, Identifiable, Hashable, Sendable {
    case editorial = "editorial"
    case neteaseDaily = "netease_daily"
    case recentSongs = "recent_songs"
    case favorites = "favorites"
    case albums = "albums"

    var id: String { rawValue }

    var title: String {
        switch self {
        case .editorial: "今日精选与电台"
        case .neteaseDaily: "网易云日推"
        case .recentSongs: "最近常听"
        case .favorites: "喜欢的歌"
        case .albums: "常听专辑"
        }
    }

    var icon: String {
        switch self {
        case .editorial: "rectangle.stack.fill"
        case .neteaseDaily: "sun.max.fill"
        case .recentSongs: "clock.arrow.circlepath"
        case .favorites: "heart.fill"
        case .albums: "square.grid.2x2.fill"
        }
    }

    /// Decodes saved prefs leniently: modules removed in later versions are dropped instead of resetting the user's order.
    static func decodeSaved(_ data: Data) -> [HomeModulePref]? {
        struct StoredPref: Decodable { let kind: String; let enabled: Bool }
        guard let stored = try? JSONDecoder().decode([StoredPref].self, from: data) else { return nil }
        return stored.compactMap { pref in
            HomeModuleKind(rawValue: pref.kind).map { HomeModulePref(kind: $0, enabled: pref.enabled) }
        }
    }

    static let defaultPrefs: [HomeModulePref] = [
        HomeModulePref(kind: .editorial, enabled: true),
        HomeModulePref(kind: .recentSongs, enabled: true),
        HomeModulePref(kind: .neteaseDaily, enabled: true),
        HomeModulePref(kind: .favorites, enabled: true),
        HomeModulePref(kind: .albums, enabled: true)
    ]
}

struct HomeModulePref: Codable, Identifiable, Equatable, Hashable, Sendable {
    let kind: HomeModuleKind
    var enabled: Bool
    var id: String { kind.rawValue }
}

// MARK: - NetEase / Multi-Source Discovery Hub Models

struct OnlineAccountState: Decodable, Equatable, Sendable {
    let loggedIn: Bool
    let nickname: String?
    let avatar: String?

    private(set) var error: String? = nil
    enum CodingKeys: String, CodingKey { case loggedIn, nickname, avatar, avatarUrl, error }

    init(loggedIn: Bool = false, nickname: String? = nil, avatar: String? = nil) {
        self.loggedIn = loggedIn
        self.nickname = nickname
        self.avatar = avatar
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.error = try? c.decodeIfPresent(String.self, forKey: .error)
        self.loggedIn = (try? c.decodeIfPresent(Bool.self, forKey: .loggedIn)) ?? false
        self.nickname = try? c.decodeIfPresent(String.self, forKey: .nickname)
        self.avatar = (try? c.decodeIfPresent(String.self, forKey: .avatar))
            ?? (try? c.decodeIfPresent(String.self, forKey: .avatarUrl))
    }
}

struct OnlinePageSection: Decodable, Identifiable, Equatable, Sendable {
    let title: String
    let tracks: [Song]
    let items: [OnlineCard]
    var id: String { title + "-\(tracks.count)-\(items.count)" }

    enum CodingKeys: String, CodingKey { case title, tracks, items }

    init(title: String, tracks: [Song] = [], items: [OnlineCard] = []) {
        self.title = title
        self.tracks = tracks
        self.items = items
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.tracks = (try? c.decodeIfPresent([Song].self, forKey: .tracks)) ?? []
        self.items = (try? c.decodeIfPresent([OnlineCard].self, forKey: .items)) ?? []
    }
}

struct OnlinePageBucket: Decodable, Equatable, Sendable {
    let title: String?
    let description: String?
    let tracks: [Song]
    let items: [OnlineCard]
    let sections: [OnlinePageSection]
    let nextOffset: Int?
    let total: Int?
    let requiresLogin: String?
    let error: String?

    enum CodingKeys: String, CodingKey {
        case title, description, tracks, items, sections, nextOffset, total, requiresLogin, error
    }

    init(title: String? = nil, description: String? = nil, tracks: [Song] = [], items: [OnlineCard] = [],
         sections: [OnlinePageSection] = [], nextOffset: Int? = nil, total: Int? = nil,
         requiresLogin: String? = nil, error: String? = nil) {
        self.title = title
        self.description = description
        self.tracks = tracks
        self.items = items
        self.sections = sections
        self.nextOffset = nextOffset
        self.total = total
        self.requiresLogin = requiresLogin
        self.error = error
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.title = try? c.decodeIfPresent(String.self, forKey: .title)
        self.description = try? c.decodeIfPresent(String.self, forKey: .description)
        self.tracks = (try? c.decodeIfPresent([Song].self, forKey: .tracks)) ?? []
        self.items = (try? c.decodeIfPresent([OnlineCard].self, forKey: .items)) ?? []
        self.sections = (try? c.decodeIfPresent([OnlinePageSection].self, forKey: .sections)) ?? []
        self.nextOffset = try? c.decodeIfPresent(Int.self, forKey: .nextOffset)
        self.total = try? c.decodeIfPresent(Int.self, forKey: .total)
        self.requiresLogin = try? c.decodeIfPresent(String.self, forKey: .requiresLogin)
        self.error = try? c.decodeIfPresent(String.self, forKey: .error)
    }
}

struct OnlineHomeResponse: Decodable, Equatable, Sendable {
    let available: Bool
    let accounts: [String: OnlineAccountState]
    let daily: OnlinePageBucket
    let fm: OnlinePageBucket
    let myPlaylists: OnlinePageBucket
    let playlists: OnlinePageBucket
    let newAlbums: OnlinePageBucket
    let newSongs: OnlinePageBucket

    enum CodingKeys: String, CodingKey {
        case available, accounts, daily, fm, myPlaylists, playlists, newAlbums, newSongs
    }

    init(available: Bool = false, accounts: [String: OnlineAccountState] = [:],
         daily: OnlinePageBucket = OnlinePageBucket(), fm: OnlinePageBucket = OnlinePageBucket(),
         myPlaylists: OnlinePageBucket = OnlinePageBucket(),
         playlists: OnlinePageBucket = OnlinePageBucket(), newAlbums: OnlinePageBucket = OnlinePageBucket(),
         newSongs: OnlinePageBucket = OnlinePageBucket()) {
        self.available = available
        self.accounts = accounts
        self.daily = daily
        self.fm = fm
        self.myPlaylists = myPlaylists
        self.playlists = playlists
        self.newAlbums = newAlbums
        self.newSongs = newSongs
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.available = (try? c.decodeIfPresent(Bool.self, forKey: .available)) ?? false
        self.accounts = (try? c.decodeIfPresent([String: OnlineAccountState].self, forKey: .accounts)) ?? [:]
        self.daily = (try? c.decodeIfPresent(OnlinePageBucket.self, forKey: .daily)) ?? OnlinePageBucket()
        self.fm = (try? c.decodeIfPresent(OnlinePageBucket.self, forKey: .fm)) ?? OnlinePageBucket()
        self.myPlaylists = (try? c.decodeIfPresent(OnlinePageBucket.self, forKey: .myPlaylists)) ?? OnlinePageBucket()
        self.playlists = (try? c.decodeIfPresent(OnlinePageBucket.self, forKey: .playlists)) ?? OnlinePageBucket()
        self.newAlbums = (try? c.decodeIfPresent(OnlinePageBucket.self, forKey: .newAlbums)) ?? OnlinePageBucket()
        self.newSongs = (try? c.decodeIfPresent(OnlinePageBucket.self, forKey: .newSongs)) ?? OnlinePageBucket()
    }
}

// MARK: - Playlist CRUD, History, Taste (Replay), AutoContinue, Tune & MV Models

struct PlaylistCreateResponse: Decodable, Sendable {
    let ok: Bool?
    let playlist: Playlist?
    let added: Int?
}

struct PlaylistEditResponse: Decodable, Sendable {
    let ok: Bool?
    let name: String?
    let added: Int?
    let removed: Bool?
    let moved: Bool?
    let verified: Bool?
    let conflict: Bool?
    let unchanged: Bool?
    let detail: String?

    var confirmsAddition: Bool { ok == true && (added ?? -1) >= 0 }
}

struct HistoryEntry: Decodable, Identifiable, Equatable, Sendable {
    let songID: String
    let title: String
    let artist: String
    let album: String
    let albumId: String?
    let duration: Double?
    let at: String
    let wherePlayed: String?
    let outcome: String?

    var id: String { "\(songID)-\(at)" }

    enum CodingKeys: String, CodingKey {
        case songID = "id"
        case title, artist, album, albumId, duration, at, outcome
        case wherePlayed = "where"
    }

    init(songID: String, title: String, artist: String, album: String, albumId: String?, duration: Double?, at: String,
         wherePlayed: String? = "here", outcome: String? = "finished") {
        self.songID = songID
        self.title = title
        self.artist = artist
        self.album = album
        self.albumId = albumId
        self.duration = duration
        self.at = at
        self.wherePlayed = wherePlayed
        self.outcome = outcome
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.songID = (try? c.decodeIfPresent(String.self, forKey: .songID)) ?? ""
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.artist = (try? c.decodeIfPresent(String.self, forKey: .artist)) ?? ""
        self.album = (try? c.decodeIfPresent(String.self, forKey: .album)) ?? ""
        self.albumId = try? c.decodeIfPresent(String.self, forKey: .albumId)
        self.duration = try? c.decodeIfPresent(Double.self, forKey: .duration)
        self.at = (try? c.decodeIfPresent(String.self, forKey: .at)) ?? ""
        self.wherePlayed = try? c.decodeIfPresent(String.self, forKey: .wherePlayed)
        self.outcome = try? c.decodeIfPresent(String.self, forKey: .outcome)
    }

    var resolvedCoverID: String? {
        if songID.hasPrefix("online:") { return songID }
        if let albumId, !albumId.isEmpty { return "al-\(albumId)" }
        return songID.isEmpty ? nil : "mf-\(songID)"
    }
}

struct MusicHistoryResponse: Decodable, Sendable {
    let entries: [HistoryEntry]
    let days: Int?

    init(entries: [HistoryEntry] = [], days: Int? = 14) {
        self.entries = entries
        self.days = days
    }
}

struct MusicTasteResponse: Decodable, Equatable, Sendable {
    struct Counts: Decodable, Equatable, Sendable {
        let plays: Int
        let finished: Int
        let skipped: Int
        let partial: Int
    }
    struct TopArtist: Decodable, Identifiable, Equatable, Sendable {
        let artist: String
        let minutes: Int
        let finished: Int
        var id: String { artist }
    }
    struct RepeatSong: Decodable, Identifiable, Equatable, Sendable {
        let songId: String
        let title: String
        let artist: String
        let finished: Int
        var id: String { songId }
        enum CodingKeys: String, CodingKey {
            case songId = "song_id"
            case title, artist, finished
        }
    }
    struct LibraryFrequent: Decodable, Identifiable, Equatable, Sendable {
        let artist: String
        let plays: Int
        var id: String { artist }
    }
    struct LibraryBlock: Decodable, Equatable, Sendable {
        let frequentArtists: [LibraryFrequent]
        enum CodingKeys: String, CodingKey { case frequentArtists = "frequent_artists" }
        init(frequentArtists: [LibraryFrequent] = []) { self.frequentArtists = frequentArtists }
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            self.frequentArtists = (try? c.decodeIfPresent([LibraryFrequent].self, forKey: .frequentArtists)) ?? []
        }
    }

    let days: Int?
    let counts: Counts?
    let topArtists: [TopArtist]
    let onRepeat: [RepeatSong]
    let byTime: [String: [String]]
    let library: LibraryBlock?

    enum CodingKeys: String, CodingKey {
        case days, counts, library
        case topArtists = "top_artists"
        case onRepeat = "on_repeat"
        case byTime = "by_time"
    }

    init(days: Int? = 30, counts: Counts? = nil, topArtists: [TopArtist] = [], onRepeat: [RepeatSong] = [],
         byTime: [String: [String]] = [:], library: LibraryBlock? = nil) {
        self.days = days
        self.counts = counts
        self.topArtists = topArtists
        self.onRepeat = onRepeat
        self.byTime = byTime
        self.library = library
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.days = try? c.decodeIfPresent(Int.self, forKey: .days)
        self.counts = try? c.decodeIfPresent(Counts.self, forKey: .counts)
        self.topArtists = (try? c.decodeIfPresent([TopArtist].self, forKey: .topArtists)) ?? []
        self.onRepeat = (try? c.decodeIfPresent([RepeatSong].self, forKey: .onRepeat)) ?? []
        self.byTime = (try? c.decodeIfPresent([String: [String]].self, forKey: .byTime)) ?? [:]
        self.library = try? c.decodeIfPresent(LibraryBlock.self, forKey: .library)
    }

    func timeBandSubtitle(for date: Date = Date(), calendar: Calendar = .current) -> String? {
        let hour = calendar.component(.hour, from: date)
        let band: String = {
            switch hour {
            case 0..<5: return "深夜"
            case 5..<11: return "早上"
            case 11..<18: return "下午"
            default: return "晚上"
            }
        }()
        let picks = (byTime[band] ?? [])
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        guard !picks.isEmpty else { return nil }
        return "\(band)常听 · \(picks.prefix(2).joined(separator: " / "))"
    }
}

struct SongMemoryNote: Codable, Identifiable, Equatable, Sendable {
    let id: Int
    let quote: String
    let createdAt: String

    enum CodingKeys: String, CodingKey {
        case id, quote
        case createdAt = "created_at"
    }

    init(id: Int, quote: String, createdAt: String = "") {
        self.id = id
        self.quote = quote
        self.createdAt = createdAt
    }
}

struct SongMemoryDayEcho: Codable, Identifiable, Equatable, Sendable {
    let date: String
    let plays: Int
    let place: String
    let summary: String

    var id: String { date }

    init(date: String, plays: Int = 1, place: String = "", summary: String = "") {
        self.date = date
        self.plays = plays
        self.place = place
        self.summary = summary
    }
}

struct SongMemoryResponse: Decodable, Equatable, Sendable {
    let ok: Bool?
    let songId: String
    let plays: Int
    let finished: Int
    let firstPlayed: String
    let lastPlayed: String
    let band: String
    let whisper: String
    let notes: [SongMemoryNote]
    let dayEchoes: [SongMemoryDayEcho]
    let loreFacts: [String]

    enum CodingKeys: String, CodingKey {
        case ok, plays, finished, band, whisper, notes
        case songId = "song_id"
        case firstPlayed = "first_played"
        case lastPlayed = "last_played"
        case dayEchoes = "day_echoes"
        case loreFacts = "lore_facts"
    }

    init(
        ok: Bool? = true,
        songId: String,
        plays: Int = 0,
        finished: Int = 0,
        firstPlayed: String = "",
        lastPlayed: String = "",
        band: String = "",
        whisper: String = "",
        notes: [SongMemoryNote] = [],
        dayEchoes: [SongMemoryDayEcho] = [],
        loreFacts: [String] = []
    ) {
        self.ok = ok
        self.songId = songId
        self.plays = plays
        self.finished = finished
        self.firstPlayed = firstPlayed
        self.lastPlayed = lastPlayed
        self.band = band
        self.whisper = whisper
        self.notes = notes
        self.dayEchoes = dayEchoes
        self.loreFacts = loreFacts
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try? c.decodeIfPresent(Bool.self, forKey: .ok)
        self.songId = (try? c.decodeIfPresent(String.self, forKey: .songId)) ?? ""
        self.plays = (try? c.decodeIfPresent(Int.self, forKey: .plays)) ?? 0
        self.finished = (try? c.decodeIfPresent(Int.self, forKey: .finished)) ?? 0
        self.firstPlayed = (try? c.decodeIfPresent(String.self, forKey: .firstPlayed)) ?? ""
        self.lastPlayed = (try? c.decodeIfPresent(String.self, forKey: .lastPlayed)) ?? ""
        self.band = (try? c.decodeIfPresent(String.self, forKey: .band)) ?? ""
        self.whisper = (try? c.decodeIfPresent(String.self, forKey: .whisper)) ?? ""
        self.notes = (try? c.decodeIfPresent([SongMemoryNote].self, forKey: .notes)) ?? []
        self.dayEchoes = (try? c.decodeIfPresent([SongMemoryDayEcho].self, forKey: .dayEchoes)) ?? []
        self.loreFacts = (try? c.decodeIfPresent([String].self, forKey: .loreFacts)) ?? []
    }
}

struct SongNoteCreateResponse: Decodable, Sendable {
    let ok: Bool?
    let id: Int?
    let duplicate: Bool?
}

struct AutoContinueToggleResponse: Decodable, Sendable {
    let on: Bool
}

struct AutoContinueBatchResponse: Decodable, Sendable {
    let on: Bool?
    let songs: [Song]
    enum CodingKeys: String, CodingKey { case on, songs }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.on = try? c.decodeIfPresent(Bool.self, forKey: .on)
        self.songs = (try? c.decodeIfPresent([Song].self, forKey: .songs)) ?? []
    }
}

struct SongMVVideo: Decodable, Identifiable, Equatable, Sendable {
    let id: String
    let title: String
    let duration: Int?
    let channel: String?
    var watchURL: URL? { URL(string: "https://www.youtube.com/watch?v=\(id)") }
}

struct SongMVResponse: Decodable, Sendable {
    let available: Bool?
    let video: SongMVVideo?
    let candidates: [SongMVVideo]
    enum CodingKeys: String, CodingKey { case available, video, candidates }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.available = try? c.decodeIfPresent(Bool.self, forKey: .available)
        self.video = try? c.decodeIfPresent(SongMVVideo.self, forKey: .video)
        self.candidates = (try? c.decodeIfPresent([SongMVVideo].self, forKey: .candidates)) ?? []
    }
}

// MARK: - Multi-Platform Discovery, Brought Songs & YouTube Ingest Models

enum OnlinePlatformSource: String, CaseIterable, Identifiable, Sendable {
    case all = "all"
    case netease = "netease"
    case qq = "qq"
    case kuwo = "kuwo"
    case youtube = "youtube"

    var id: String { rawValue }

    var label: String {
        switch self {
        case .all: "全部"
        case .netease: "网易云"
        case .qq: "QQ音乐"
        case .kuwo: "酷我"
        case .youtube: "YouTube"
        }
    }
}

struct BroughtSong: Decodable, Identifiable, Equatable, Sendable {
    let id: Int
    let ref: String
    let title: String
    let artist: String
    let why: String
    let status: String
    let libraryId: String?
    let day: String

    enum CodingKeys: String, CodingKey {
        case id, ref, title, artist, why, status, day
        case libraryId = "library_id"
    }

    init(id: Int, ref: String = "", title: String, artist: String, why: String,
         status: String = "in_library", libraryId: String? = nil, day: String = "") {
        self.id = id
        self.ref = ref
        self.title = title
        self.artist = artist
        self.why = why
        self.status = status
        self.libraryId = libraryId
        self.day = day
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(Int.self, forKey: .id)) ?? 0
        self.ref = (try? c.decodeIfPresent(String.self, forKey: .ref)) ?? ""
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.artist = (try? c.decodeIfPresent(String.self, forKey: .artist)) ?? ""
        self.why = (try? c.decodeIfPresent(String.self, forKey: .why)) ?? ""
        self.status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? ""
        self.libraryId = try? c.decodeIfPresent(String.self, forKey: .libraryId)
        self.day = (try? c.decodeIfPresent(String.self, forKey: .day)) ?? ""
    }

    var playableSong: Song {
        let sid = (libraryId?.isEmpty == false ? libraryId! : (ref.hasPrefix("online:") ? ref : "online:\(ref)"))
        let cover = sid.hasPrefix("online:") ? sid : "mf-\(sid)"
        let parts = ref.split(separator: ":")
        let provider = (parts.first == "online" ? parts.dropFirst().first : parts.first).map(String.init)
        return Song(id: sid, title: title, artist: artist, album: "", duration: nil, coverArt: cover, provider: provider)
    }
}

struct BroughtResponse: Decodable, Equatable, Sendable {
    let on: Bool
    let available: Bool
    let left: Int
    let songs: [BroughtSong]

    func resolvedTracks(in database: LibraryDatabase) -> [Song] {
        songs.map { item in
            item.libraryId.flatMap { database.song(id: $0) } ?? item.playableSong
        }
    }

    enum CodingKeys: String, CodingKey { case on, available, left, songs }

    init(on: Bool = true, available: Bool = true, left: Int = 0, songs: [BroughtSong] = []) {
        self.on = on
        self.available = available
        self.left = left
        self.songs = songs
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.on = (try? c.decodeIfPresent(Bool.self, forKey: .on)) ?? false
        self.available = (try? c.decodeIfPresent(Bool.self, forKey: .available)) ?? false
        self.left = (try? c.decodeIfPresent(Int.self, forKey: .left)) ?? 0
        let rawSongs = (try? c.decodeIfPresent([BroughtSong].self, forKey: .songs)) ?? []
        let hiddenStatuses: Set<String> = ["withdrawn", "refused", "failed"]
        self.songs = rawSongs.filter { !hiddenStatuses.contains($0.status.lowercased()) }
    }
}

struct BringTriggerResponse: Decodable, Sendable {
    let started: Bool
    let reason: String?
}

struct YouTubePlanDetail: Decodable, Sendable {
    let name: String?
    let title: String?
    let artist: String?
    let album: String?
    let duration: Double?
    let thumbnail: String?
}

struct YouTubePlanResponse: Decodable, Sendable {
    let plan: YouTubePlanDetail?
    let title: String?
    let artist: String?
    let album: String?
    let duration: Double?
    let thumbnail: String?
    let warning: String?
    let alreadyInLibrary: Bool?

    var resolvedTitle: String? {
        for candidate in [plan?.name, plan?.title, title] {
            if let s = candidate?.trimmingCharacters(in: .whitespacesAndNewlines), !s.isEmpty { return s }
        }
        return nil
    }

    var resolvedArtist: String? {
        for candidate in [plan?.artist, artist] {
            if let s = candidate?.trimmingCharacters(in: .whitespacesAndNewlines), !s.isEmpty { return s }
        }
        return nil
    }

    var resolvedAlbum: String? {
        for candidate in [plan?.album, album] {
            if let s = candidate?.trimmingCharacters(in: .whitespacesAndNewlines), !s.isEmpty { return s }
        }
        return nil
    }

    var isAlreadyInLibrary: Bool { alreadyInLibrary == true }
}

// MARK: - Short-Term Listening Moments & Recommendation Exposure

enum MusicMomentKind: String, Codable, CaseIterable, Equatable, Hashable, Sendable {
    case cool
    case more
    case off
}

struct MusicMoment: Codable, Identifiable, Equatable, Hashable, Sendable {
    let songId: String
    let kind: MusicMomentKind
    let title: String
    let artist: String
    let remaining: Double
    let createdAt: String?

    var id: String { songId }

    enum CodingKeys: String, CodingKey {
        case songId = "song_id"
        case kind, title, artist, remaining
        case createdAt = "created_at"
    }

    init(
        songId: String,
        kind: MusicMomentKind,
        title: String = "",
        artist: String = "",
        remaining: Double = 1.0,
        createdAt: String? = nil
    ) {
        self.songId = songId
        self.kind = kind
        self.title = title
        self.artist = artist
        self.remaining = remaining
        self.createdAt = createdAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.songId = try c.decode(String.self, forKey: .songId)
        self.kind = (try? c.decode(MusicMomentKind.self, forKey: .kind)) ?? .off
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.artist = (try? c.decodeIfPresent(String.self, forKey: .artist)) ?? ""
        self.remaining = (try? c.decodeIfPresent(Double.self, forKey: .remaining)) ?? 1.0
        self.createdAt = try? c.decodeIfPresent(String.self, forKey: .createdAt)
    }
}

struct MusicMomentsResponse: Codable, Equatable, Sendable {
    let moments: [MusicMoment]

    init(moments: [MusicMoment] = []) {
        self.moments = moments
    }

    enum CodingKeys: String, CodingKey { case moments }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.moments = (try? c.decodeIfPresent([MusicMoment].self, forKey: .moments)) ?? []
    }
}

struct MusicMomentSetResponse: Codable, Equatable, Sendable {
    let ok: Bool?
    let kind: MusicMomentKind?
    let moments: [MusicMoment]

    init(ok: Bool? = true, kind: MusicMomentKind? = nil, moments: [MusicMoment] = []) {
        self.ok = ok
        self.kind = kind
        self.moments = moments
    }

    enum CodingKeys: String, CodingKey { case ok, kind, moments }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try? c.decodeIfPresent(Bool.self, forKey: .ok)
        self.kind = try? c.decodeIfPresent(MusicMomentKind.self, forKey: .kind)
        self.moments = (try? c.decodeIfPresent([MusicMoment].self, forKey: .moments)) ?? []
    }
}

struct RecPresentedItem: Codable, Equatable, Hashable, Sendable {
    let batch: String
    let songId: String

    enum CodingKeys: String, CodingKey {
        case batch
        case songId = "song_id"
    }
}

struct RecPresentedResponse: Codable, Equatable, Sendable {
    let ok: Bool?
    let marked: Int

    init(ok: Bool? = true, marked: Int = 0) {
        self.ok = ok
        self.marked = marked
    }

    enum CodingKeys: String, CodingKey { case ok, marked }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try? c.decodeIfPresent(Bool.self, forKey: .ok)
        self.marked = (try? c.decodeIfPresent(Int.self, forKey: .marked)) ?? 0
    }
}
