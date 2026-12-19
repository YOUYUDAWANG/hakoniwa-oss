import CoreGraphics
import Foundation

/// Per-artwork framing adjustment persisted by `imageId`.
/// `scale` is relative to aspect-fill baseline (`1.0...2.8`); `offsetX` / `offsetY` are normalized
/// overhang fractions (`-1.0...1.0`) so panning can never expose empty bars on any screen edge.
struct ArtCropTransform: Codable, Equatable, Sendable {
    var scale: Double
    var offsetX: Double
    var offsetY: Double

    static let identity = ArtCropTransform(scale: 1.0, offsetX: 0.0, offsetY: 0.0)
    static let minScale: Double = 1.0
    static let maxScale: Double = 2.8

    init(scale: Double = 1.0, offsetX: Double = 0.0, offsetY: Double = 0.0) {
        self.scale = min(Self.maxScale, max(Self.minScale, scale.isFinite ? scale : 1.0))
        self.offsetX = min(1.0, max(-1.0, offsetX.isFinite ? offsetX : 0.0))
        self.offsetY = min(1.0, max(-1.0, offsetY.isFinite ? offsetY : 0.0))
    }

    var isIdentity: Bool {
        abs(scale - 1.0) < 0.005 && abs(offsetX) < 0.005 && abs(offsetY) < 0.005
    }

    struct Layout: Equatable {
        let renderedSize: CGSize
        let maxPan: CGSize
        let offset: CGSize
    }

    /// True proportional aspect-fill layout: guarantees `renderedSize.width >= canvasSize.width`
    /// and `renderedSize.height >= canvasSize.height` with zero distortion and clamped pan offset.
    func layout(imageSize: CGSize, canvasSize: CGSize) -> Layout {
        let cw = (canvasSize.width.isFinite && canvasSize.width > 1) ? canvasSize.width : 1
        let ch = (canvasSize.height.isFinite && canvasSize.height > 1) ? canvasSize.height : 1
        let iw = (imageSize.width.isFinite && imageSize.width > 1) ? imageSize.width : cw
        let ih = (imageSize.height.isFinite && imageSize.height > 1) ? imageSize.height : ch
        let baseScale = max(cw / iw, ch / ih)
        let clampedScale = CGFloat(min(Self.maxScale, max(Self.minScale, scale.isFinite ? scale : 1.0)))
        let rw = max(cw, iw * baseScale * clampedScale)
        let rh = max(ch, ih * baseScale * clampedScale)
        let maxX = max(0, (rw - cw) * 0.5)
        let maxY = max(0, (rh - ch) * 0.5)
        let ox = CGFloat(min(1.0, max(-1.0, offsetX.isFinite ? offsetX : 0.0))) * maxX
        let oy = CGFloat(min(1.0, max(-1.0, offsetY.isFinite ? offsetY : 0.0))) * maxY
        return Layout(
            renderedSize: CGSize(width: rw, height: rh),
            maxPan: CGSize(width: maxX, height: maxY),
            offset: CGSize(width: ox, height: oy)
        )
    }

    func applying(panDelta: CGSize, imageSize: CGSize, canvasSize: CGSize) -> ArtCropTransform {
        let dx = panDelta.width.isFinite ? panDelta.width : 0
        let dy = panDelta.height.isFinite ? panDelta.height : 0
        let cur = layout(imageSize: imageSize, canvasSize: canvasSize)
        let nx: Double = cur.maxPan.width > 0.5
            ? min(1.0, max(-1.0, Double((cur.offset.width + dx) / cur.maxPan.width)))
            : 0.0
        let ny: Double = cur.maxPan.height > 0.5
            ? min(1.0, max(-1.0, Double((cur.offset.height + dy) / cur.maxPan.height)))
            : 0.0
        return ArtCropTransform(scale: scale, offsetX: nx, offsetY: ny)
    }

    func applying(magnification: CGFloat) -> ArtCropTransform {
        let m = magnification.isFinite && magnification > 0 ? Double(magnification) : 1.0
        return ArtCropTransform(scale: scale * m, offsetX: offsetX, offsetY: offsetY)
    }

    func clamped(imageSize: CGSize, canvasSize: CGSize) -> ArtCropTransform {
        let cur = layout(imageSize: imageSize, canvasSize: canvasSize)
        let nx = cur.maxPan.width > 0.5 ? offsetX : 0.0
        let ny = cur.maxPan.height > 0.5 ? offsetY : 0.0
        return ArtCropTransform(scale: scale, offsetX: nx, offsetY: ny)
    }

    /// Atomic joint pinch + pan transaction evaluated against a single `anchorTransform` snapshot.
    /// Eliminates coordinate drift and oscillation when pinching and dragging simultaneously.
    func applyingJoint(
        panDelta: CGSize,
        magnification: CGFloat,
        imageSize: CGSize,
        canvasSize: CGSize
    ) -> ArtCropTransform {
        let dx = panDelta.width.isFinite ? panDelta.width : 0
        let dy = panDelta.height.isFinite ? panDelta.height : 0
        let m = magnification.isFinite && magnification > 0 ? Double(magnification) : 1.0
        let newScale = min(Self.maxScale, max(Self.minScale, scale * m))
        let anchorLayout = layout(imageSize: imageSize, canvasSize: canvasSize)
        let nextBase = ArtCropTransform(scale: newScale, offsetX: 0, offsetY: 0)
        let nextLayout = nextBase.layout(imageSize: imageSize, canvasSize: canvasSize)
        let ratio = CGFloat(newScale / max(0.001, scale))
        let rawX = anchorLayout.offset.width * ratio + dx
        let rawY = anchorLayout.offset.height * ratio + dy
        let nx: Double = nextLayout.maxPan.width > 0.5
            ? min(1.0, max(-1.0, Double(rawX / nextLayout.maxPan.width)))
            : 0.0
        let ny: Double = nextLayout.maxPan.height > 0.5
            ? min(1.0, max(-1.0, Double(rawY / nextLayout.maxPan.height)))
            : 0.0
        return ArtCropTransform(scale: newScale, offsetX: nx, offsetY: ny)
    }
}

// MARK: - Orientation, Isolation & Creator Modes

enum SongArtOrientation: String, Codable, CaseIterable, Identifiable, Hashable, Sendable {
    case portrait = "portrait"
    case landscape = "landscape"

    var id: String { rawValue }

    init(isLandscape: Bool) {
        self = isLandscape ? .landscape : .portrait
    }

    var isPortrait: Bool { self == .portrait }
    var isLandscape: Bool { self == .landscape }

    var label: String {
        switch self {
        case .portrait: "竖屏"
        case .landscape: "横屏"
        }
    }
}

/// 切歌防串台四元组：(songID, orientation, clientToken, storyID)
struct SongArtIsolationTuple: Equatable, Hashable, Sendable {
    let songID: String
    let orientation: SongArtOrientation
    let clientToken: String?
    let storyID: Int?

    init(songID: String, orientation: SongArtOrientation = .portrait, clientToken: String? = nil, storyID: Int? = nil) {
        self.songID = songID
        self.orientation = orientation
        self.clientToken = clientToken
        self.storyID = storyID
    }

    func matches(currentSongID: String?, currentOrientation: SongArtOrientation? = nil) -> Bool {
        guard let currentSongID, !currentSongID.isEmpty, currentSongID == songID else { return false }
        if let currentOrientation, currentOrientation != orientation { return false }
        return true
    }
}

enum SongArtCreatorMode: String, CaseIterable, Identifiable, Hashable, Sendable {
    case single = "single"
    case triple = "triple"
    case story = "story"

    var id: String { rawValue }

    var label: String {
        switch self {
        case .single: "单张"
        case .triple: "三连"
        case .story: "连续故事"
        }
    }
}

enum SongArtBatchMode: String, CaseIterable, Identifiable, Hashable, Sendable {
    case diff = "diff"
    case same = "same"

    var id: String { rawValue }

    var label: String {
        switch self {
        case .diff: "不同脑洞"
        case .same: "同画抽卡"
        }
    }
}

// MARK: - Story Models (Zero Dialogue Bubble Invariant)

enum SongArtNarrativeMode: String, Codable, CaseIterable, Identifiable, Hashable, Sendable {
    case auto = "auto"
    case film = "film"
    case comic4 = "comic4"
    case montage = "montage"

    var id: String { rawValue }

    var label: String {
        switch self {
        case .auto: "智能适配"
        case .film: "短篇电影"
        case .comic4: "四格漫画"
        case .montage: "梦境蒙太奇"
        }
    }

    var shortLabel: String {
        switch self {
        case .auto: "智能"
        case .film: "电影"
        case .comic4: "四格"
        case .montage: "蒙太奇"
        }
    }

    var defaultSceneCount: Int {
        switch self {
        case .comic4: 4
        case .auto, .film, .montage: 6
        }
    }

    var icon: String {
        switch self {
        case .auto: "sparkles"
        case .film: "film"
        case .comic4: "square.grid.2x2"
        case .montage: "cloud.moon"
        }
    }
}

enum SongArtStoryTransition: String, Codable, CaseIterable, Hashable, Sendable {
    case dissolve = "dissolve"
    case cut = "cut"
    case drift = "drift"
    case breath = "breath"

    init(from decoder: Decoder) throws {
        let raw = (try? decoder.singleValueContainer().decode(String.self))?.lowercased() ?? "dissolve"
        self = SongArtStoryTransition(rawValue: raw) ?? .dissolve
    }

    /// 按用户 14:09 铁律 #5（零缓慢拖动入场）：全部收紧为短促干净的纯光学交叉淡化
    var duration: TimeInterval {
        switch self {
        case .cut: 0.12
        case .dissolve: 0.26
        case .drift: 0.26
        case .breath: 0.30
        }
    }
}

enum SongArtStoryStatus: String, Codable, Hashable, Sendable {
    case planning = "planning"
    case anchoring = "anchoring"
    case generating = "generating"
    case ready = "ready"
    case partial = "partial"
    case failed = "failed"

    init(from decoder: Decoder) throws {
        let raw = (try? decoder.singleValueContainer().decode(String.self))?.lowercased() ?? "planning"
        self = SongArtStoryStatus(rawValue: raw) ?? .planning
    }

    var isInFlight: Bool {
        switch self {
        case .planning, .anchoring, .generating: true
        case .ready, .partial, .failed: false
        }
    }

    var isTerminal: Bool { !isInFlight }

    var label: String {
        switch self {
        case .planning: "构思分镜"
        case .anchoring: "锚定第 1 幕"
        case .generating: "并发绘制中"
        case .ready: "已完成"
        case .partial: "部分完成"
        case .failed: "未画成"
        }
    }
}

enum SongArtSceneStatus: String, Codable, Hashable, Sendable {
    case pending = "pending"
    case ready = "ready"
    case failed = "failed"

    init(from decoder: Decoder) throws {
        let raw = (try? decoder.singleValueContainer().decode(String.self))?.lowercased() ?? "pending"
        self = SongArtSceneStatus(rawValue: raw) ?? .pending
    }
}

/// 单幕分镜模型：按用户拍板铁律 #2，彻底不暴露或解码任何对白气泡字段。
struct SongArtStoryScene: Decodable, Identifiable, Equatable, Sendable {
    let id: Int
    let sceneNo: Int
    let summary: String
    let sectionId: String
    let startMs: Int
    let endMs: Int
    let transition: SongArtStoryTransition
    let shotType: String
    let isDetailShot: Bool
    let characters: [String]
    let imageId: Int?
    let url: String
    let thumbUrl: String
    let status: SongArtSceneStatus
    let error: String

    var isReady: Bool { status == .ready && !url.isEmpty }
    var isFailed: Bool { status == .failed }
    var isPending: Bool { status == .pending }

    var timeLabel: String {
        let totalSeconds = max(0, startMs / 1000)
        return String(format: "%d:%02d", totalSeconds / 60, totalSeconds % 60)
    }

    enum CodingKeys: String, CodingKey {
        case id
        case sceneNo = "scene_no"
        case summary
        case sectionId = "section_id"
        case startMs = "start_ms"
        case endMs = "end_ms"
        case transition
        case shotType = "shot_type"
        case isDetailShot = "is_detail_shot"
        case characters
        case imageId = "image_id"
        case url
        case thumbUrl = "thumb_url"
        case status
        case error
    }

    init(
        id: Int,
        sceneNo: Int,
        summary: String = "",
        sectionId: String = "",
        startMs: Int = 0,
        endMs: Int = 0,
        transition: SongArtStoryTransition = .dissolve,
        shotType: String = "",
        isDetailShot: Bool = false,
        characters: [String] = [],
        imageId: Int? = nil,
        url: String = "",
        thumbUrl: String = "",
        status: SongArtSceneStatus = .pending,
        error: String = ""
    ) {
        self.id = id
        self.sceneNo = sceneNo
        self.summary = summary
        self.sectionId = sectionId
        self.startMs = startMs
        self.endMs = endMs
        self.transition = transition
        self.shotType = shotType
        self.isDetailShot = isDetailShot
        self.characters = characters
        self.imageId = imageId
        self.url = url
        self.thumbUrl = thumbUrl
        self.status = status
        self.error = error
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(Int.self, forKey: .id)) ?? 0
        self.sceneNo = (try? c.decodeIfPresent(Int.self, forKey: .sceneNo)) ?? 1
        self.summary = (try? c.decodeIfPresent(String.self, forKey: .summary)) ?? ""
        self.sectionId = (try? c.decodeIfPresent(String.self, forKey: .sectionId)) ?? ""
        self.startMs = (try? c.decodeIfPresent(Int.self, forKey: .startMs)) ?? 0
        self.endMs = (try? c.decodeIfPresent(Int.self, forKey: .endMs)) ?? 0
        self.transition = (try? c.decodeIfPresent(SongArtStoryTransition.self, forKey: .transition)) ?? .dissolve
        self.shotType = (try? c.decodeIfPresent(String.self, forKey: .shotType)) ?? ""
        self.isDetailShot = (try? c.decodeIfPresent(Bool.self, forKey: .isDetailShot)) ?? false
        self.characters = (try? c.decodeIfPresent([String].self, forKey: .characters)) ?? []
        self.imageId = try? c.decodeIfPresent(Int.self, forKey: .imageId)
        self.url = (try? c.decodeIfPresent(String.self, forKey: .url)) ?? ""
        self.thumbUrl = (try? c.decodeIfPresent(String.self, forKey: .thumbUrl)) ?? ""
        self.status = (try? c.decodeIfPresent(SongArtSceneStatus.self, forKey: .status)) ?? .pending
        self.error = (try? c.decodeIfPresent(String.self, forKey: .error)) ?? ""
    }
}

/// 连续故事模型：按用户拍板铁律 #2，彻底不暴露或启用对白气泡模式。
struct SongArtStory: Decodable, Identifiable, Equatable, Sendable {
    let id: Int
    let songId: String
    let title: String
    let artist: String
    let orientation: String
    let narrativeMode: SongArtNarrativeMode
    let narrativeLabel: String
    let styleKey: String
    let storyTitle: String
    let logline: String
    let sceneCount: Int
    let durationMs: Int
    let parentStoryId: Int?
    let branchFromScene: Int?
    let atelierWorkId: Int?
    let anchorImageId: Int?
    let status: SongArtStoryStatus
    let error: String
    let userNote: String
    let readyCount: Int
    let createdAt: String
    let scenes: [SongArtStoryScene]

    var isPortrait: Bool { orientation.lowercased() == "portrait" }
    var isInFlight: Bool { status.isInFlight }

    var branchLabel: String {
        if let k = branchFromScene, k > 0 {
            return "分支 @\(k)幕"
        }
        return "主线"
    }

    var readyScenes: [SongArtStoryScene] {
        scenes.filter(\.isReady)
    }

    var sortedScenes: [SongArtStoryScene] {
        scenes.sorted { $0.sceneNo < $1.sceneNo }
    }

    func canRedraw(sceneNo: Int) -> Bool {
        guard status != .planning else { return false }
        if sceneNo > 1 && anchorImageId == nil { return false }
        guard let sc = scenes.first(where: { $0.sceneNo == sceneNo }) else { return false }
        return sc.status == .ready || sc.status == .failed
    }

    func canBranch(fromScene k: Int) -> Bool {
        guard k >= 1, k < max(sceneCount, scenes.count) else { return false }
        let ordered = sortedScenes
        guard ordered.count >= k else { return false }
        return ordered.prefix(k).allSatisfy(\.isReady)
    }

    enum CodingKeys: String, CodingKey {
        case id
        case songId = "song_id"
        case title, artist, orientation
        case narrativeMode = "narrative_mode"
        case narrativeLabel = "narrative_label"
        case styleKey = "style_key"
        case storyTitle = "story_title"
        case logline
        case sceneCount = "scene_count"
        case durationMs = "duration_ms"
        case parentStoryId = "parent_story_id"
        case branchFromScene = "branch_from_scene"
        case atelierWorkId = "atelier_work_id"
        case anchorImageId = "anchor_image_id"
        case status, error
        case userNote = "user_note"
        case readyCount = "ready_count"
        case createdAt = "created_at"
        case scenes
    }

    init(
        id: Int,
        songId: String,
        title: String = "",
        artist: String = "",
        orientation: String = "portrait",
        narrativeMode: SongArtNarrativeMode = .film,
        narrativeLabel: String = "短篇电影",
        styleKey: String = "film",
        storyTitle: String = "",
        logline: String = "",
        sceneCount: Int = 6,
        durationMs: Int = 0,
        parentStoryId: Int? = nil,
        branchFromScene: Int? = nil,
        atelierWorkId: Int? = nil,
        anchorImageId: Int? = nil,
        status: SongArtStoryStatus = .ready,
        error: String = "",
        userNote: String = "",
        readyCount: Int? = nil,
        createdAt: String = "",
        scenes: [SongArtStoryScene] = []
    ) {
        self.id = id
        self.songId = songId
        self.title = title
        self.artist = artist
        self.orientation = orientation
        self.narrativeMode = narrativeMode
        self.narrativeLabel = narrativeLabel
        self.styleKey = styleKey
        self.storyTitle = storyTitle
        self.logline = logline
        self.sceneCount = sceneCount
        self.durationMs = durationMs
        self.parentStoryId = parentStoryId
        self.branchFromScene = branchFromScene
        self.atelierWorkId = atelierWorkId
        self.anchorImageId = anchorImageId
        self.status = status
        self.error = error
        self.userNote = userNote
        self.readyCount = readyCount ?? scenes.filter(\.isReady).count
        self.createdAt = createdAt
        self.scenes = scenes
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(Int.self, forKey: .id)) ?? 0
        self.songId = (try? c.decodeIfPresent(String.self, forKey: .songId)) ?? ""
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        self.artist = (try? c.decodeIfPresent(String.self, forKey: .artist)) ?? ""
        self.orientation = (try? c.decodeIfPresent(String.self, forKey: .orientation)) ?? "portrait"
        let rawMode = (try? c.decodeIfPresent(String.self, forKey: .narrativeMode)) ?? "film"
        self.narrativeMode = SongArtNarrativeMode(rawValue: rawMode) ?? .film
        self.narrativeLabel = (try? c.decodeIfPresent(String.self, forKey: .narrativeLabel)) ?? self.narrativeMode.label
        self.styleKey = (try? c.decodeIfPresent(String.self, forKey: .styleKey)) ?? "film"
        self.storyTitle = (try? c.decodeIfPresent(String.self, forKey: .storyTitle)) ?? ""
        self.logline = (try? c.decodeIfPresent(String.self, forKey: .logline)) ?? ""
        let decodedScenes = (try? c.decodeIfPresent([SongArtStoryScene].self, forKey: .scenes)) ?? []
        self.scenes = decodedScenes
        self.sceneCount = (try? c.decodeIfPresent(Int.self, forKey: .sceneCount)) ?? decodedScenes.count
        self.durationMs = (try? c.decodeIfPresent(Int.self, forKey: .durationMs)) ?? 0
        self.parentStoryId = try? c.decodeIfPresent(Int.self, forKey: .parentStoryId)
        self.branchFromScene = try? c.decodeIfPresent(Int.self, forKey: .branchFromScene)
        self.atelierWorkId = try? c.decodeIfPresent(Int.self, forKey: .atelierWorkId)
        self.anchorImageId = try? c.decodeIfPresent(Int.self, forKey: .anchorImageId)
        self.status = (try? c.decodeIfPresent(SongArtStoryStatus.self, forKey: .status)) ?? .planning
        self.error = (try? c.decodeIfPresent(String.self, forKey: .error)) ?? ""
        self.userNote = (try? c.decodeIfPresent(String.self, forKey: .userNote)) ?? ""
        self.readyCount = (try? c.decodeIfPresent(Int.self, forKey: .readyCount)) ?? decodedScenes.filter(\.isReady).count
        self.createdAt = (try? c.decodeIfPresent(String.self, forKey: .createdAt)) ?? ""
    }
}

struct SongArtStoriesResponse: Decodable, Sendable {
    let ok: Bool?
    let stories: [SongArtStory]
    let error: String?

    enum CodingKeys: String, CodingKey { case ok, stories, error }

    init(ok: Bool? = true, stories: [SongArtStory] = [], error: String? = nil) {
        self.ok = ok
        self.stories = stories
        self.error = error
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try? c.decodeIfPresent(Bool.self, forKey: .ok)
        self.stories = (try? c.decodeIfPresent([SongArtStory].self, forKey: .stories)) ?? []
        self.error = try? c.decodeIfPresent(String.self, forKey: .error)
    }
}

struct SongArtStoryEnvelope: Decodable, Sendable {
    let ok: Bool?
    let story: SongArtStory?
    let error: String?
}

// MARK: - Queue Tracking & Cancel

struct SongArtQueueItem: Decodable, Identifiable, Equatable, Sendable {
    let id: String
    let clientToken: String
    let kind: String
    let songId: String
    let variant: String
    let label: String
    let count: Int
    let note: String
    let state: String
    let orientation: String

    var isOptimistic: Bool { id.hasPrefix("opt-") }

    var stateLabel: String {
        switch state.lowercased() {
        case "storyboarding", "planning": "构思分镜"
        case "anchoring": "锚定第 1 幕"
        case "running", "generating": "绘制中"
        default: "排队中"
        }
    }

    enum CodingKeys: String, CodingKey {
        case id
        case clientToken = "client_token"
        case kind
        case songId = "song_id"
        case variant, label, count, note, state, orientation
    }

    init(
        id: String,
        clientToken: String = "",
        kind: String = "atelier",
        songId: String = "",
        variant: String = "",
        label: String = "曲绘",
        count: Int = 1,
        note: String = "",
        state: String = "queued",
        orientation: String = "portrait"
    ) {
        self.id = id
        self.clientToken = clientToken
        self.kind = kind
        self.songId = songId
        self.variant = variant
        self.label = label
        self.count = count
        self.note = note
        self.state = state
        self.orientation = orientation
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? UUID().uuidString
        self.clientToken = (try? c.decodeIfPresent(String.self, forKey: .clientToken)) ?? ""
        self.kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? "atelier"
        self.songId = (try? c.decodeIfPresent(String.self, forKey: .songId)) ?? ""
        self.variant = (try? c.decodeIfPresent(String.self, forKey: .variant)) ?? ""
        self.label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? "曲绘"
        self.count = max(1, (try? c.decodeIfPresent(Int.self, forKey: .count)) ?? 1)
        self.note = (try? c.decodeIfPresent(String.self, forKey: .note)) ?? ""
        self.state = (try? c.decodeIfPresent(String.self, forKey: .state)) ?? "queued"
        self.orientation = (try? c.decodeIfPresent(String.self, forKey: .orientation)) ?? "portrait"
    }
}

struct SongArtCancelQueueResponse: Decodable, Sendable {
    let ok: Bool?
    let cancelled: Bool?
    let error: String?
}

struct SongArtArchiveResponse: Decodable, Sendable {
    let ok: Bool?
    let imageId: Int?
    let archived: Bool?
    let error: String?

    enum CodingKeys: String, CodingKey {
        case ok, archived, error
        case imageId = "image_id"
    }
}

// MARK: - 13 Styles × 4 Families

enum SongArtStyleFamily: String, CaseIterable, Identifiable, Hashable, Sendable {
    case filmAnime = "film_anime"
    case paperBook = "paper_book"
    case printEastern = "print_eastern"
    case sketchPointillism = "sketch_pointillism"

    var id: String { rawValue }

    var title: String {
        switch self {
        case .filmAnime: "胶片与动画"
        case .paperBook: "纸本与绘本"
        case .printEastern: "版画与东方"
        case .sketchPointillism: "油彩与色粉"
        }
    }

    /// 精确对齐后端 `STYLE_CATALOG` 共 13 款精选主力画风
    var styleKeys: [String] {
        switch self {
        case .filmAnime:
            ["film", "cel90s", "xilmo"]
        case .paperBook:
            ["pencil", "oilpastel", "signac"]
        case .printEastern:
            ["monotype", "shinhanga"]
        case .sketchPointillism:
            ["bonnard", "oil", "pastel", "impasto", "pissarro"]
        }
    }

    private var legacyStyleKeys: [String] {
        switch self {
        case .filmAnime: ["movie"]
        case .paperBook: ["editorial", "aquatint", "papercut", "cyanotype", "riso", "watercolor", "gouache"]
        case .printEastern: ["nihonga"]
        case .sketchPointillism: ["fechin", "genga", "croquis", "mineral"]
        }
    }

    static let allDefaultCatalog: [SongArtStyleChoice] = [
        // 胶片与动画 (3)
        .init(key: "film", label: "胶片水彩"),
        .init(key: "cel90s", label: "90年代赛璐珞"),
        .init(key: "xilmo", label: "夕末厚涂画布"),
        // 纸本与绘本 (3)
        .init(key: "pencil", label: "彩铅水粉绘本"),
        .init(key: "oilpastel", label: "油画棒刮画"),
        .init(key: "signac", label: "水彩点彩手稿"),
        // 版画与东方 (2)
        .init(key: "monotype", label: "单版滚墨画"),
        .init(key: "shinhanga", label: "新版画木刻"),
        // 油彩与色粉 (5)
        .init(key: "bonnard", label: "色粉斑驳点彩"),
        .init(key: "oil", label: "柔润古典油彩"),
        .init(key: "pastel", label: "炭笔色粉速写"),
        .init(key: "impasto", label: "印象阔笔油画"),
        .init(key: "pissarro", label: "干笔散点写生")
    ]

    static let legacyStyleCatalog: [SongArtStyleChoice] = [
        .init(key: "movie", label: "清透剧场美术"),
        .init(key: "nihonga", label: "岩彩烧银箔"),
        .init(key: "editorial", label: "杂志编辑风"),
        .init(key: "aquatint", label: "铜版蚀刻淡彩"),
        .init(key: "papercut", label: "和纸叠层影箱"),
        .init(key: "cyanotype", label: "蓝晒金泥手稿"),
        .init(key: "riso", label: "复古丝网画报"),
        .init(key: "watercolor", label: "透明水彩"),
        .init(key: "gouache", label: "水粉手绘"),
        .init(key: "fechin", label: "炭条刮刀速写"),
        .init(key: "genga", label: "粗铅原画草图"),
        .init(key: "croquis", label: "枯笔错位淡彩"),
        .init(key: "mineral", label: "麻纸枯墨散点")
    ]

    static func family(forKey key: String) -> SongArtStyleFamily {
        let lower = key.lowercased()
        for family in allCases where family.styleKeys.contains(lower) || family.legacyStyleKeys.contains(lower) {
            return family
        }
        return .filmAnime
    }

    static func grouped(from catalog: [SongArtStyleChoice]) -> [(family: SongArtStyleFamily, styles: [SongArtStyleChoice])] {
        let source = catalog.isEmpty ? allDefaultCatalog : catalog
        let byKey = Dictionary(source.map { ($0.key.lowercased(), $0) }, uniquingKeysWith: { first, _ in first })
        let fallbackByKey = Dictionary(allDefaultCatalog.map { ($0.key.lowercased(), $0) }, uniquingKeysWith: { first, _ in first })
        return allCases.map { family in
            let items: [SongArtStyleChoice] = family.styleKeys.compactMap { key in
                byKey[key] ?? fallbackByKey[key]
            }
            return (family: family, styles: items)
        }
    }

    static func label(forKey key: String, in catalog: [SongArtStyleChoice] = []) -> String {
        let lower = key.lowercased()
        if let hit = catalog.first(where: { $0.key.lowercased() == lower }) { return hit.label }
        if let hit = allDefaultCatalog.first(where: { $0.key.lowercased() == lower }) { return hit.label }
        if let hit = legacyStyleCatalog.first(where: { $0.key.lowercased() == lower }) { return hit.label }
        return key
    }

    static func quickStyleChoices(
        favoriteStyles: [String],
        catalog: [SongArtStyleChoice],
        limit: Int = 2
    ) -> [SongArtStyleChoice] {
        guard limit > 0 else { return [] }
        let source = catalog.isEmpty ? allDefaultCatalog : catalog
        let byKey = Dictionary(
            (source + allDefaultCatalog).map { ($0.key.lowercased(), $0) },
            uniquingKeysWith: { first, _ in first }
        )
        var picked: [SongArtStyleChoice] = []
        var seen: Set<String> = []
        for rawKey in favoriteStyles + ["film", "bonnard", "pencil", "cel90s"] {
            let key = rawKey.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            guard !key.isEmpty, seen.insert(key).inserted, let choice = byKey[key] else { continue }
            picked.append(choice)
            if picked.count >= limit { break }
        }
        return picked
    }
}

// MARK: - Outfit & Shot Director Chips

/// 6 档穿搭控制：默认原版立绘（不传芯片）+ 5 枚后端 outfit 导演芯片
enum SongArtOutfitChip: String, CaseIterable, Identifiable, Hashable, Sendable {
    case original = "original"
    case casual = "casual"
    case stage = "stage"
    case uniform = "uniform"
    case lounge = "lounge"
    case seasonal = "seasonal"

    var id: String { rawValue }

    var label: String {
        switch self {
        case .original: "原版立绘"
        case .casual: "日常私服"
        case .stage: "演出舞台"
        case .uniform: "制服"
        case .lounge: "居家慵懒"
        case .seasonal: "季节衣装"
        }
    }

    var shortLabel: String {
        switch self {
        case .original: "原版立绘"
        case .casual: "私服"
        case .stage: "舞台"
        case .uniform: "制服"
        case .lounge: "居家"
        case .seasonal: "季节"
        }
    }

    var chipKey: String? {
        self == .original ? nil : rawValue
    }

    var storyNoteHint: String? {
        switch self {
        case .original: nil
        case .casual: "人物穿贴合歌曲氛围的日常私服"
        case .stage: "人物处于演出或舞台演唱状态，穿舞台服装与配饰"
        case .uniform: "穿校园制服或学院风着装"
        case .lounge: "居家放松慵懒状态，穿舒适轻便居家服"
        case .seasonal: "穿贴合季节氛围的特色衣装（如大衣、针织或夏装浴衣）"
        }
    }
}

/// 6 枚镜头与氛围导演芯片
enum SongArtShotChip: String, CaseIterable, Identifiable, Hashable, Sendable {
    case frameInFrame = "frame_in_frame"
    case wide = "wide"
    case closeup = "closeup"
    case sunset = "sunset"
    case rainNight = "rain_night"
    case stage = "stage"

    var id: String { rawValue }

    var label: String {
        switch self {
        case .frameInFrame: "画中画"
        case .wide: "远景"
        case .closeup: "近景"
        case .sunset: "黄昏"
        case .rainNight: "雨夜"
        case .stage: "舞台"
        }
    }

    var icon: String {
        switch self {
        case .frameInFrame: "viewfinder"
        case .wide: "mountain.2"
        case .closeup: "person.crop.square"
        case .sunset: "sun.horizon"
        case .rainNight: "cloud.rain"
        case .stage: "sparkles.tv"
        }
    }
}

// MARK: - Cast Subject, Catalog & Saved Lineups

enum SongArtSubjectMode: String, CaseIterable, Identifiable, Hashable, Sendable {
    case song = "song"
    case character = "character"
    case scenery = "scenery"
    case nijikaCast = "nijika_cast"
    case mix = "mix"
    case cast = "cast"

    var id: String { rawValue }

    var label: String {
        switch self {
        case .song: "按歌自由"
        case .character: "原作角色"
        case .scenery: "纯风景"
        case .nijikaCast: "虹夏同框"
        case .mix: "角色混搭"
        case .cast: "选定角色"
        }
    }
}

enum SongArtCastCountMode: String, CaseIterable, Identifiable, Hashable, Sendable {
    case auto = "auto"
    case all = "all"
    case pick = "pick"
    case few = "few"

    var id: String { rawValue }

    var label: String {
        switch self {
        case .auto: "看团大小"
        case .all: "全员"
        case .pick: "按歌挑"
        case .few: "一两人"
        }
    }
}

struct SongArtCastMember: Decodable, Identifiable, Equatable, Hashable, Sendable {
    let name: String
    let aliases: [String]
    let soloVariant: String?

    var id: String { name }

    enum CodingKeys: String, CodingKey {
        case name, aliases
        case soloVariant = "solo_variant"
    }

    init(name: String, aliases: [String] = [], soloVariant: String? = nil) {
        self.name = name
        self.aliases = aliases
        self.soloVariant = soloVariant
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? ""
        self.aliases = (try? c.decodeIfPresent([String].self, forKey: .aliases)) ?? []
        self.soloVariant = try? c.decodeIfPresent(String.self, forKey: .soloVariant)
    }
}

struct SongArtCastSubunit: Decodable, Identifiable, Equatable, Hashable, Sendable {
    let label: String
    let members: [String]
    var id: String { label }

    init(label: String, members: [String]) {
        self.label = label
        self.members = members
    }
}

struct SongArtCastOption: Decodable, Identifiable, Equatable, Hashable, Sendable {
    let key: String
    let label: String
    let aliases: [String]
    let members: [SongArtCastMember]
    let subunits: [SongArtCastSubunit]

    var id: String { key }

    init(key: String, label: String, aliases: [String] = [], members: [SongArtCastMember] = [], subunits: [SongArtCastSubunit] = []) {
        self.key = key
        self.label = label
        self.aliases = aliases
        self.members = members
        self.subunits = subunits
    }

    enum CodingKeys: String, CodingKey {
        case key, label, aliases, members, subunits
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.key = (try? c.decodeIfPresent(String.self, forKey: .key)) ?? ""
        self.label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? self.key
        self.aliases = (try? c.decodeIfPresent([String].self, forKey: .aliases)) ?? []
        self.members = (try? c.decodeIfPresent([SongArtCastMember].self, forKey: .members)) ?? []
        self.subunits = (try? c.decodeIfPresent([SongArtCastSubunit].self, forKey: .subunits)) ?? []
    }
}

struct SongArtCastGroup: Decodable, Identifiable, Equatable, Hashable, Sendable {
    let label: String
    let units: [SongArtCastOption]
    var id: String { label }

    init(label: String, units: [SongArtCastOption]) {
        self.label = label
        self.units = units
    }

    enum CodingKeys: String, CodingKey { case label, units }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? ""
        self.units = (try? c.decodeIfPresent([SongArtCastOption].self, forKey: .units)) ?? []
    }
}

/// 兼容解析后端动态 JSON（列表形态 `[{label, units}]` 或空缺）
struct SongArtCastCatalog: Decodable, Equatable, Sendable {
    let groups: [SongArtCastGroup]

    init(groups: [SongArtCastGroup] = []) {
        self.groups = groups
    }

    init(from decoder: Decoder) throws {
        if let container = try? decoder.singleValueContainer(),
           let list = try? container.decode([SongArtCastGroup].self) {
            self.groups = list
            return
        }
        self.groups = []
    }

    var allUnits: [SongArtCastOption] {
        groups.flatMap(\.units)
    }

    func search(_ query: String) -> [SongArtCastOption] {
        let clean = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !clean.isEmpty else { return allUnits }
        return allUnits.filter { unit in
            if unit.label.lowercased().contains(clean) || unit.key.lowercased().contains(clean) { return true }
            if unit.aliases.contains(where: { $0.lowercased().contains(clean) }) { return true }
            return unit.members.contains { m in
                m.name.lowercased().contains(clean) || m.aliases.contains(where: { $0.lowercased().contains(clean) })
            }
        }
    }

    static func summaryText(subject: String, cast: [String: [String]?]?, count: String?, catalog: SongArtCastCatalog) -> String {
        catalog.summaryText(subject: subject, cast: cast, count: count)
    }

    /// 跨端共享的选角切换纯函数：在 Swift 中对 `[String: [String]?]` 必须使用 `updateValue(nil, forKey:)`
    /// 才能写入「整团参与 (`null`)」，绝不能写 `dict[key] = nil`（那会直接删除键！）。
    static func toggleUnit(
        _ teamKey: String,
        in currentCast: [String: [String]?],
        currentSubject: String
    ) -> (subject: String, cast: [String: [String]?]) {
        var next = currentCast
        if next.keys.contains(teamKey) {
            next.removeValue(forKey: teamKey)
        } else {
            next.updateValue(nil, forKey: teamKey)
        }
        let nextSub: String = (currentSubject == "mix") ? "mix" : (next.isEmpty ? "song" : "cast")
        return (nextSub, next)
    }

    static func isMemberPicked(team: String, name: String, in cast: [String: [String]?]) -> Bool {
        guard let entry = cast[team] else { return false }
        if let list = entry { return list.contains(name) }
        return true
    }

    static func toggleMember(
        team: String,
        name: String,
        allMembers: [String],
        in currentCast: [String: [String]?],
        currentSubject: String
    ) -> (subject: String, cast: [String: [String]?]) {
        var next = currentCast
        if let existingOpt = next[team] {
            if var list = existingOpt {
                if let idx = list.firstIndex(of: name) {
                    list.remove(at: idx)
                    if list.isEmpty { next.removeValue(forKey: team) }
                    else { next[team] = list }
                } else {
                    list.append(name)
                    if !allMembers.isEmpty && Set(list).count >= Set(allMembers).count && allMembers.allSatisfy({ list.contains($0) }) {
                        next.updateValue(nil, forKey: team)
                    } else {
                        next[team] = list
                    }
                }
            } else {
                let remaining = allMembers.filter { $0 != name }
                if remaining.isEmpty { next.removeValue(forKey: team) }
                else { next[team] = remaining }
            }
        } else {
            next[team] = [name]
        }
        let nextSub: String = (currentSubject == "mix") ? "mix" : (next.isEmpty ? "song" : "cast")
        return (nextSub, next)
    }

    static func toggleSubunit(
        team: String,
        members: [String],
        in currentCast: [String: [String]?],
        currentSubject: String
    ) -> (subject: String, cast: [String: [String]?]) {
        var next = currentCast
        let currentList = (next[team] ?? nil) ?? []
        let allIn = !members.isEmpty && currentList.count == members.count && members.allSatisfy { currentList.contains($0) }
        if allIn {
            next.removeValue(forKey: team)
        } else {
            next[team] = members
        }
        let nextSub: String = (currentSubject == "mix") ? "mix" : (next.isEmpty ? "song" : "cast")
        return (nextSub, next)
    }

    func summaryText(subject: String, cast: [String: [String]?]?, count: String?) -> String {
        let mode = SongArtSubjectMode(rawValue: subject) ?? .song
        let countLabel = SongArtCastCountMode(rawValue: count ?? "auto")?.label ?? "看团大小"
        if mode == .cast || mode == .mix, let cast, !cast.isEmpty {
            let names: [String] = cast.keys.sorted().compactMap { teamKey in
                let unitLabel = allUnits.first(where: { $0.key == teamKey })?.label ?? teamKey
                if let picked = cast[teamKey] ?? nil, !picked.isEmpty {
                    return picked.count <= 2 ? picked.joined(separator: " · ") : "\(unitLabel) \(picked.count)人"
                }
                return unitLabel
            }
            if !names.isEmpty {
                let prefix = names.prefix(2).joined(separator: " × ")
                return "\(prefix) · \(countLabel)"
            }
        }
        return mode.label
    }

    static let fallbackDemo: SongArtCastCatalog = SongArtCastCatalog(groups: [
        SongArtCastGroup(label: "乐队与音乐番", units: [
            SongArtCastOption(
                key: "kessoku",
                label: "結束バンド",
                aliases: ["结束乐队", "孤独摇滚", "bocchi"],
                members: [
                    .init(name: "伊地知虹夏", aliases: ["虹夏", "nijika"]),
                    .init(name: "後藤ひとり", aliases: ["波奇", "一里", "bocchi"]),
                    .init(name: "山田リョウ", aliases: ["凉", "ryo"]),
                    .init(name: "喜多郁代", aliases: ["喜多", "kita"])
                ]
            ),
            SongArtCastOption(
                key: "mygo",
                label: "MyGO!!!!!",
                aliases: ["迷子"],
                members: [
                    .init(name: "高松燈", aliases: ["灯"]),
                    .init(name: "千早愛音", aliases: ["爱音"]),
                    .init(name: "要楽奈", aliases: ["乐奈"]),
                    .init(name: "長崎そよ", aliases: ["爽世"]),
                    .init(name: "椎名立希", aliases: ["立希"])
                ]
            ),
            SongArtCastOption(
                key: "togenashi",
                label: "トゲナシトゲアリ",
                aliases: ["无刺有刺", "gbc"],
                members: [
                    .init(name: "井芹仁菜", aliases: ["仁菜"]),
                    .init(name: "河原木桃香", aliases: ["桃香"]),
                    .init(name: "安和すばる", aliases: ["昴"]),
                    .init(name: "海老塚智", aliases: ["智"]),
                    .init(name: "ルパ", aliases: ["rupa"])
                ]
            )
        ]),
        SongArtCastGroup(label: "偶像大师", units: [
            SongArtCastOption(
                key: "imas_cg",
                label: "灰姑娘女孩",
                aliases: ["cgss", "デレマス"],
                members: [
                    .init(name: "依田芳乃", aliases: ["芳乃", "yoshino"]),
                    .init(name: "久川凪", aliases: ["凪", "nagi"]),
                    .init(name: "久川颯", aliases: ["颯", "飒", "hayate"]),
                    .init(name: "藤原肇", aliases: ["肇", "hajime"]),
                    .init(name: "橘ありす", aliases: ["橘爱丽丝", "ありす", "arisu"]),
                    .init(name: "櫻井桃華", aliases: ["樱井桃华", "桃華", "桃华", "momoka"]),
                    .init(name: "双葉杏", aliases: ["双叶杏", "あんず", "anzu"]),
                    .init(name: "輿水幸子", aliases: ["舆水幸子", "幸子", "sachiko"]),
                    .init(name: "神崎蘭子", aliases: ["神崎兰子", "蘭子", "兰子", "ranko"]),
                    .init(name: "鷺沢文香", aliases: ["鹭泽文香", "文香", "fumika"]),
                    .init(name: "諸星きらり", aliases: ["诸星琪拉莉", "琪拉莉", "きらり", "kirari"]),
                    .init(name: "二宮飛鳥", aliases: ["二宫飞鸟", "飛鳥", "飞鸟", "asuka"]),
                    .init(name: "白坂小梅", aliases: ["小梅", "koume"]),
                    .init(name: "星輝子", aliases: ["星辉子", "輝子", "辉子", "syoko"])
                ],
                subunits: [
                    .init(label: "miroir", members: ["久川凪", "久川颯"]),
                    .init(label: "山紫水明", members: ["依田芳乃", "藤原肇"]),
                    .init(label: "U149", members: ["橘ありす", "櫻井桃華"]),
                    .init(label: "あんきら", members: ["双葉杏", "諸星きらり"]),
                    .init(label: "Dark Illuminate", members: ["神崎蘭子", "二宮飛鳥"]),
                    .init(label: "142's", members: ["輿水幸子", "白坂小梅", "星輝子"]),
                    .init(label: "文香＆ありす", members: ["鷺沢文香", "橘ありす"])
                ]
            ),
            SongArtCastOption(
                key: "imas_ml",
                label: "百万现场",
                aliases: ["mltd", "ミリマス", "ミリシタ"],
                members: [
                    .init(name: "周防桃子", aliases: ["桃子", "momoko"]),
                    .init(name: "箱崎星梨花", aliases: ["星梨花", "serika"]),
                    .init(name: "望月杏奈", aliases: ["杏奈", "あんな"]),
                    .init(name: "七尾百合子", aliases: ["百合子", "yuriko"]),
                    .init(name: "中谷育", aliases: ["小育", "いく", "iku"]),
                    .init(name: "北沢志保", aliases: ["北泽志保", "志保", "shiho"])
                ],
                subunits: [
                    .init(label: "成長Chu→LOVER!!", members: ["望月杏奈", "七尾百合子"]),
                    .init(label: "桃子＆育", members: ["周防桃子", "中谷育"]),
                    .init(label: "星梨花＆志保", members: ["箱崎星梨花", "北沢志保"])
                ]
            ),
            SongArtCastOption(
                key: "imas_sc",
                label: "闪耀色彩",
                aliases: ["sc", "シャニマス"],
                members: [
                    .init(name: "杜野凛世", aliases: ["凛世", "rinze"]),
                    .init(name: "福丸小糸", aliases: ["小糸", "koito"]),
                    .init(name: "浅倉透", aliases: ["透", "toru"]),
                    .init(name: "樋口円香", aliases: ["円香", "圆香", "madoka"]),
                    .init(name: "市川雛菜", aliases: ["雛菜", "雏菜", "hinana"]),
                    .init(name: "小宮果穂", aliases: ["小宫果穗", "果穂", "果穗", "kaho"]),
                    .init(name: "大崎甜花", aliases: ["甜花", "tenka"]),
                    .init(name: "大崎甘奈", aliases: ["甘奈", "amana"]),
                    .init(name: "西城樹里", aliases: ["西城树里", "樹里", "树里", "juri"]),
                    .init(name: "桑山千雪", aliases: ["千雪", "chiyuki"])
                ],
                subunits: [
                    .init(label: "ノクチル", members: ["浅倉透", "樋口円香", "福丸小糸", "市川雛菜"]),
                    .init(label: "放課後クライマックスガールズ", members: ["小宮果穂", "杜野凛世", "西城樹里"]),
                    .init(label: "アルストロメリア", members: ["大崎甘奈", "大崎甜花", "桑山千雪"]),
                    .init(label: "甜甘姉妹", members: ["大崎甜花", "大崎甘奈"])
                ]
            )
        ]),
        SongArtCastGroup(label: "虚拟歌手", units: [
            SongArtCastOption(
                key: "vsinger",
                label: "歌姬与V",
                aliases: ["VOCALOID", "鹿乃"],
                members: [
                    .init(name: "鹿乃", aliases: ["kano", "鹿乃まほろ"]),
                    .init(name: "湊あくあ", aliases: ["凑阿库娅", "阿夸"]),
                    .init(name: "星街すいせい", aliases: ["星街彗星", "星街"]),
                    .init(name: "初音ミク", aliases: ["初音未来", "miku"]),
                    .init(name: "名取さな", aliases: ["名取纱那"])
                ]
            )
        ]),
        SongArtCastGroup(label: "游戏少女", units: [
            SongArtCastOption(
                key: "wuthering",
                label: "鸣潮",
                aliases: ["鳴潮", "Wuthering Waves", "星炬学院"],
                members: [
                    .init(name: "达妮娅", aliases: ["娅娅", "ダーニャ", "Denia"]),
                    .init(name: "西格莉卡", aliases: ["粑粑柑", "耙耙柑", "シグリカ", "Sigrika"])
                ],
                subunits: [
                    .init(label: "星炬学院", members: ["达妮娅", "西格莉卡"])
                ]
            )
        ]),
        SongArtCastGroup(label: "校园与日常", units: [
            SongArtCastOption(
                key: "aqours",
                label: "Aqours",
                aliases: ["水团", "沼津"],
                members: [
                    .init(name: "高海千歌", aliases: ["千歌"]),
                    .init(name: "桜内梨子", aliases: ["梨子"]),
                    .init(name: "渡辺曜", aliases: ["曜"]),
                    .init(name: "津島善子", aliases: ["善子"])
                ]
            )
        ])
    ])
}

struct SongArtLineupRole: Codable, Identifiable, Equatable, Hashable, Sendable {
    let team: String
    let name: String
    var id: String { "\(team)::\(name)" }
}

struct SongArtLineup: Identifiable, Equatable, Hashable, Sendable {
    let roles: [SongArtLineupRole]

    var id: String {
        roles.sorted { ($0.team, $0.name) < ($1.team, $1.name) }
            .map(\.id)
            .joined(separator: "|")
    }

    var displayLabel: String {
        roles.map(\.name).joined(separator: " · ")
    }

    var asCastDictionary: [String: [String]] {
        var dict: [String: [String]] = [:]
        for role in roles {
            dict[role.team, default: []].append(role.name)
        }
        return dict
    }

    var asIdeaCastPayload: [[String: String]] {
        roles.map { ["team": $0.team, "name": $0.name] }
    }
}

struct SongArtLineupsResponse: Decodable, Sendable {
    let ok: Bool?
    let lineups: [SongArtLineup]
    let error: String?

    enum CodingKeys: String, CodingKey { case ok, lineups, error }

    init(ok: Bool? = true, lineups: [SongArtLineup] = [], error: String? = nil) {
        self.ok = ok
        self.lineups = lineups
        self.error = error
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try? c.decodeIfPresent(Bool.self, forKey: .ok)
        let rawRows = (try? c.decodeIfPresent([[SongArtLineupRole]].self, forKey: .lineups)) ?? []
        self.lineups = rawRows.filter { !$0.isEmpty }.map { SongArtLineup(roles: $0) }
        self.error = try? c.decodeIfPresent(String.self, forKey: .error)
    }
}

// MARK: - Unified Idea Generator (Pure On-Device Zero-Quota Preview)

enum SongArtIdeaKind: String, CaseIterable, Identifiable, Hashable, Sendable {
    case encounter = "encounter"
    case parallel = "parallel"
    case lyric = "lyric"
    case mystery = "mystery"

    var id: String { rawValue }

    var label: String {
        switch self {
        case .encounter: "意外相遇"
        case .parallel: "平行世界"
        case .lyric: "歌词瞬间"
        case .mystery: "命运盲盒"
        }
    }

    var icon: String {
        switch self {
        case .encounter: "person.2.wave.2"
        case .parallel: "sparkles.rectangle.stack"
        case .lyric: "quote.opening"
        case .mystery: "gift"
        }
    }
}

struct SongArtIdeaLocks: Equatable, Sendable {
    var roles: Bool = false
    var style: Bool = false
    var premise: Bool = false
}

struct SongArtIdeaDraft: Identifiable, Equatable, Sendable {
    let id: UUID
    let kind: SongArtIdeaKind
    let title: String
    let prompt: String
    let castSummary: String
    let roles: [SongArtLineupRole]
    let styleKey: String
    let styleLabel: String
    let isBlindMystery: Bool

    init(
        id: UUID = UUID(),
        kind: SongArtIdeaKind,
        title: String,
        prompt: String,
        castSummary: String,
        roles: [SongArtLineupRole],
        styleKey: String,
        styleLabel: String,
        isBlindMystery: Bool = false
    ) {
        self.id = id
        self.kind = kind
        self.title = title
        self.prompt = prompt
        self.castSummary = castSummary
        self.roles = roles
        self.styleKey = styleKey
        self.styleLabel = styleLabel
        self.isBlindMystery = isBlindMystery
    }

    var clientTokenPrefix: String {
        isBlindMystery ? "opt-blind-idea-" : "opt-idea-"
    }
}

enum SongArtIdeaGenerator: Sendable {
    private static let encounterScenarios: [String] = [
        "雨停后的下北泽中古唱片店门口，意外在同一张黑胶前伸手相碰",
        "深夜末班电车空荡的车厢里，并排靠窗分享一副有线耳机",
        "黄昏河堤阶梯的自动贩卖机旁，递出一罐还冒着凉气的橘子汽水",
        "演出开场前的狭小后台走廊，在暖色钨丝灯下小声对一下节拍",
        "午后飘着咖啡香的临街小店靠窗位，摊开手写歌词本聊起下一次巡演",
        "夏日祭散场后的巷口拐角，路灯把拉长的影子叠在一起"
    ]

    private static let parallelScenarios: [String] = [
        "如果把这首歌搬到海风微凉的港町旧书店二楼，阳光斜落在木地板与乐谱上",
        "雨夜东京高架桥下的微光便利店外，提着乐器盒等一场快停的阵雨",
        "雪后初晴的清晨天台，呼出的白气混进远方电车经过的回响",
        "旧胶片放映室里的微尘光束下，安静听完一首未公开的现场母带",
        "秋末落叶铺满的坡道车站月台，远景留白里刚好驶来一班橘色慢车",
        "深夜录音室只留一盏台灯，玻璃窗映出城市远处的点点霓虹"
    ]

    private static let mysteryHints: [String] = [
        "成图前不剧透角色与画风，交由命运盲盒随机配对",
        "随机抽取跨作角色与 13 款主力画风，出图那一刻再揭晓",
        "隐藏本次阵容与画风组合，等待一幅意料之外的专属曲绘"
    ]

    static func pickBlindStyle(
        catalog: [SongArtStyleChoice] = [],
        excluding: Set<String> = []
    ) -> SongArtStyleChoice {
        let source = catalog.isEmpty ? SongArtStyleFamily.allDefaultCatalog : catalog
        let pool = source.filter { !excluding.contains($0.key) }
        let candidates = pool.isEmpty ? source : pool
        return candidates.randomElement() ?? SongArtStyleChoice(key: "film", label: "胶片水彩")
    }

    /// 纯端侧本地预演生成（零网络请求、零配额消耗）；支持按槽位锁定角色 / 画风 / 桥段。
    static func generate(
        kind: SongArtIdeaKind,
        catalog: SongArtCastCatalog? = nil,
        styleCatalog: [SongArtStyleChoice] = [],
        favorites: [String] = [],
        song: Song? = nil,
        lyricLines: [String] = [],
        previous: SongArtIdeaDraft? = nil,
        locks: SongArtIdeaLocks = SongArtIdeaLocks(),
        excludingPrompt: String? = nil
    ) -> SongArtIdeaDraft {
        let effectiveCatalog = (catalog?.allUnits.isEmpty == false) ? catalog! : SongArtCastCatalog.fallbackDemo
        let units = effectiveCatalog.allUnits.filter { !$0.members.isEmpty }

        let pickedStyle: SongArtStyleChoice = {
            if locks.style, let prev = previous, !prev.styleKey.isEmpty, !prev.isBlindMystery {
                return SongArtStyleChoice(key: prev.styleKey, label: prev.styleLabel)
            }
            let excludeSet: Set<String> = previous.map { [$0.styleKey] } ?? []
            return pickBlindStyle(catalog: styleCatalog, excluding: excludeSet)
        }()

        switch kind {
        case .encounter:
            let selectedRoles = (locks.roles && previous?.roles.isEmpty == false)
                ? previous!.roles
                : pickCrossUnitRoles(from: units, count: Int.random(in: 2...3), favorites: favorites)
            let names = selectedRoles.map(\.name).joined(separator: " × ")
            let prompt: String = {
                if locks.premise, let prev = previous, prev.kind == .encounter {
                    if let colon = prev.prompt.firstIndex(of: "：") {
                        let tail = String(prev.prompt[prev.prompt.index(after: colon)...])
                        return names.isEmpty ? tail : "\(names)：\(tail)"
                    }
                    return prev.prompt
                }
                let scenario = pickNonRepeating(from: encounterScenarios, excluding: excludingPrompt)
                return names.isEmpty ? scenario : "\(names)：\(scenario)"
            }()
            return SongArtIdeaDraft(
                kind: .encounter,
                title: "意外相遇",
                prompt: prompt,
                castSummary: names.isEmpty ? "跨作双人" : names,
                roles: selectedRoles,
                styleKey: pickedStyle.key,
                styleLabel: pickedStyle.label,
                isBlindMystery: false
            )

        case .parallel:
            let selectedRoles = (locks.roles && previous?.roles.isEmpty == false)
                ? previous!.roles
                : pickSingleUnitRoles(from: units, favorites: favorites)
            let names = selectedRoles.map(\.name).joined(separator: " · ")
            let songTag = song.map { "《\($0.title)》" } ?? "这首歌"
            let prompt: String = {
                if locks.premise, let prev = previous, prev.kind == .parallel {
                    return prev.prompt
                }
                let scenario = pickNonRepeating(from: parallelScenarios, excluding: excludingPrompt)
                return "\(songTag)的平行时空：\(scenario)"
            }()
            return SongArtIdeaDraft(
                kind: .parallel,
                title: "平行世界",
                prompt: prompt,
                castSummary: names.isEmpty ? "平行境遇" : names,
                roles: selectedRoles,
                styleKey: pickedStyle.key,
                styleLabel: pickedStyle.label,
                isBlindMystery: false
            )

        case .lyric:
            let selectedRoles = (locks.roles && previous?.roles.isEmpty == false)
                ? previous!.roles
                : pickSingleUnitRoles(from: units, favorites: favorites)
            let names = selectedRoles.map(\.name).joined(separator: " · ")
            let cleanLines = lyricLines
                .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                .filter { $0.count >= 4 }
            let prompt: String = {
                if locks.premise, let prev = previous, prev.kind == .lyric {
                    return prev.prompt
                }
                if !cleanLines.isEmpty {
                    let picked = pickNonRepeating(from: cleanLines, excluding: excludingPrompt)
                    return "以这句歌词为画面中心：「\(picked)」"
                }
                let songTag = song.map { "《\($0.title)》" } ?? "这首歌"
                return "把\(songTag)最触动的一瞬间定格成单幅映画"
            }()
            return SongArtIdeaDraft(
                kind: .lyric,
                title: "歌词瞬间",
                prompt: prompt,
                castSummary: names.isEmpty ? "歌词意境" : names,
                roles: selectedRoles,
                styleKey: pickedStyle.key,
                styleLabel: pickedStyle.label,
                isBlindMystery: false
            )

        case .mystery:
            let selectedRoles = pickCrossUnitRoles(from: units, count: 2, favorites: favorites)
            let hint = pickNonRepeating(from: mysteryHints, excluding: excludingPrompt)
            return SongArtIdeaDraft(
                kind: .mystery,
                title: "命运盲盒",
                prompt: hint,
                castSummary: "角色与画风出图揭晓",
                roles: selectedRoles,
                styleKey: pickedStyle.key,
                styleLabel: "随机画风",
                isBlindMystery: true
            )
        }
    }

    private static func pickNonRepeating(from list: [String], excluding: String?) -> String {
        let filtered = list.filter { $0 != excluding }
        return (filtered.isEmpty ? list : filtered).randomElement() ?? ""
    }

    private static func pickCrossUnitRoles(from units: [SongArtCastOption], count: Int, favorites: [String]) -> [SongArtLineupRole] {
        guard !units.isEmpty else { return [] }
        var shuffled = units.shuffled()
        var out: [SongArtLineupRole] = []
        if let fav = favorites.shuffled().first {
            for unit in shuffled {
                if let member = unit.members.first(where: { $0.name == fav }) {
                    out.append(SongArtLineupRole(team: unit.key, name: member.name))
                    shuffled.removeAll { $0.key == unit.key }
                    break
                }
            }
        }
        for unit in shuffled where out.count < count {
            if let member = unit.members.randomElement() {
                out.append(SongArtLineupRole(team: unit.key, name: member.name))
            }
        }
        return out
    }

    private static func pickSingleUnitRoles(from units: [SongArtCastOption], favorites: [String]) -> [SongArtLineupRole] {
        guard !units.isEmpty else { return [] }
        if let fav = favorites.shuffled().first {
            for unit in units {
                if let member = unit.members.first(where: { $0.name == fav }) {
                    return [SongArtLineupRole(team: unit.key, name: member.name)]
                }
            }
        }
        guard let unit = units.randomElement(), let member = unit.members.randomElement() else { return [] }
        return [SongArtLineupRole(team: unit.key, name: member.name)]
    }
}

// MARK: - Character Reference Deck Models

struct SongArtDeckCandidate: Decodable, Identifiable, Equatable, Sendable {
    let imageId: Int?
    let url: String
    let thumbUrl: String
    let sourceUrl: String
    let label: String
    let source: String

    var id: String {
        if let imageId { return "id-\(imageId)" }
        return "url-\(url.isEmpty ? sourceUrl : url)"
    }

    enum CodingKeys: String, CodingKey {
        case imageId = "image_id"
        case url
        case thumbUrl = "thumb_url"
        case sourceUrl = "source_url"
        case label, source
    }

    init(imageId: Int? = nil, url: String, thumbUrl: String? = nil, sourceUrl: String = "", label: String = "", source: String = "cache") {
        self.imageId = imageId
        self.url = url
        self.thumbUrl = thumbUrl ?? url
        self.sourceUrl = sourceUrl
        self.label = label
        self.source = source
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.imageId = try? c.decodeIfPresent(Int.self, forKey: .imageId)
        let rawUrl = (try? c.decodeIfPresent(String.self, forKey: .url)) ?? ""
        self.url = rawUrl
        self.thumbUrl = (try? c.decodeIfPresent(String.self, forKey: .thumbUrl)) ?? rawUrl
        self.sourceUrl = (try? c.decodeIfPresent(String.self, forKey: .sourceUrl)) ?? ""
        self.label = (try? c.decodeIfPresent(String.self, forKey: .label)) ?? ""
        self.source = (try? c.decodeIfPresent(String.self, forKey: .source)) ?? "cache"
    }
}

struct SongArtDeckActive: Decodable, Equatable, Sendable {
    let scope: String
    let characterName: String
    let imageIds: [Int]
    let sourceUrl: String

    var isLocked: Bool {
        scope == "song" || scope == "artist"
    }

    var summaryLabel: String {
        if isLocked {
            let name = characterName.isEmpty ? "已锁形象" : characterName
            let countPart = imageIds.count > 1 ? " · \(imageIds.count)套" : ""
            return "已锁：\(name)\(countPart)"
        }
        return characterName.isEmpty ? "自动识别" : "自动 · \(characterName)"
    }

    enum CodingKeys: String, CodingKey {
        case scope
        case characterName = "character_name"
        case imageIds = "image_ids"
        case sourceUrl = "source_url"
    }

    init(scope: String = "none", characterName: String = "", imageIds: [Int] = [], sourceUrl: String = "") {
        self.scope = scope
        self.characterName = characterName
        self.imageIds = imageIds
        self.sourceUrl = sourceUrl
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.scope = (try? c.decodeIfPresent(String.self, forKey: .scope)) ?? "none"
        self.characterName = (try? c.decodeIfPresent(String.self, forKey: .characterName)) ?? ""
        self.imageIds = (try? c.decodeIfPresent([Int].self, forKey: .imageIds)) ?? []
        self.sourceUrl = (try? c.decodeIfPresent(String.self, forKey: .sourceUrl)) ?? ""
    }
}

struct SongArtDeckResponse: Decodable, Equatable, Sendable {
    let ok: Bool?
    let songId: String
    let artistKey: String
    let canLockArtist: Bool
    let active: SongArtDeckActive
    let candidates: [SongArtDeckCandidate]
    let error: String?

    static let maxLockedLooks = 6

    enum CodingKeys: String, CodingKey {
        case ok
        case songId = "song_id"
        case artistKey = "artist_key"
        case canLockArtist = "can_lock_artist"
        case active, candidates, error
    }

    init(
        ok: Bool? = true,
        songId: String = "",
        artistKey: String = "",
        canLockArtist: Bool = false,
        active: SongArtDeckActive = SongArtDeckActive(),
        candidates: [SongArtDeckCandidate] = [],
        error: String? = nil
    ) {
        self.ok = ok
        self.songId = songId
        self.artistKey = artistKey
        self.canLockArtist = canLockArtist
        self.active = active
        self.candidates = candidates
        self.error = error
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try? c.decodeIfPresent(Bool.self, forKey: .ok)
        self.songId = (try? c.decodeIfPresent(String.self, forKey: .songId)) ?? ""
        self.artistKey = (try? c.decodeIfPresent(String.self, forKey: .artistKey)) ?? ""
        self.canLockArtist = (try? c.decodeIfPresent(Bool.self, forKey: .canLockArtist)) ?? false
        self.active = (try? c.decodeIfPresent(SongArtDeckActive.self, forKey: .active)) ?? SongArtDeckActive()
        self.candidates = (try? c.decodeIfPresent([SongArtDeckCandidate].self, forKey: .candidates)) ?? []
        self.error = try? c.decodeIfPresent(String.self, forKey: .error)
    }
}

struct SongArtDeckSearchResponse: Decodable, Sendable {
    let ok: Bool?
    let songId: String
    let query: String
    let candidates: [SongArtDeckCandidate]
    let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case songId = "song_id"
        case query, candidates, error
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try? c.decodeIfPresent(Bool.self, forKey: .ok)
        self.songId = (try? c.decodeIfPresent(String.self, forKey: .songId)) ?? ""
        self.query = (try? c.decodeIfPresent(String.self, forKey: .query)) ?? ""
        self.candidates = (try? c.decodeIfPresent([SongArtDeckCandidate].self, forKey: .candidates)) ?? []
        self.error = try? c.decodeIfPresent(String.self, forKey: .error)
    }
}

// MARK: - Album Prefs & Batch Fill

struct SongArtAlbumPrefs: Decodable, Equatable, Sendable {
    let ok: Bool?
    let albumId: String
    let albumName: String
    let artistName: String
    let styleKey: String
    let styleLabel: String
    let subject: String
    let error: String?

    enum CodingKeys: String, CodingKey {
        case ok
        case albumId = "album_id"
        case albumName = "album_name"
        case artistName = "artist_name"
        case styleKey = "style_key"
        case styleLabel = "style_label"
        case subject, error
    }

    init(
        ok: Bool? = true,
        albumId: String = "",
        albumName: String = "",
        artistName: String = "",
        styleKey: String = "",
        styleLabel: String = "",
        subject: String = "",
        error: String? = nil
    ) {
        self.ok = ok
        self.albumId = albumId
        self.albumName = albumName
        self.artistName = artistName
        self.styleKey = styleKey
        self.styleLabel = styleLabel
        self.subject = subject
        self.error = error
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try? c.decodeIfPresent(Bool.self, forKey: .ok)
        self.albumId = (try? c.decodeIfPresent(String.self, forKey: .albumId)) ?? ""
        self.albumName = (try? c.decodeIfPresent(String.self, forKey: .albumName)) ?? ""
        self.artistName = (try? c.decodeIfPresent(String.self, forKey: .artistName)) ?? ""
        self.styleKey = (try? c.decodeIfPresent(String.self, forKey: .styleKey)) ?? ""
        self.styleLabel = (try? c.decodeIfPresent(String.self, forKey: .styleLabel)) ?? ""
        self.subject = (try? c.decodeIfPresent(String.self, forKey: .subject)) ?? ""
        self.error = try? c.decodeIfPresent(String.self, forKey: .error)
    }
}

struct SongArtAlbumFillResponse: Decodable, Equatable, Sendable {
    let ok: Bool?
    let albumId: String
    let styleKey: String
    let styleLabel: String
    let queued: Int
    let alreadyReady: Int
    let pending: Int
    let remaining: Int
    let totalTracks: Int
    let error: String?

    var toastSummary: String {
        if ok == false, let error, !error.isEmpty { return error }
        if queued > 0 && remaining > 0 {
            return "已排队 \(queued) 首，余 \(remaining) 首"
        }
        if queued > 0 {
            return "已排队补画 \(queued) 首"
        }
        if pending > 0 {
            return "已有 \(pending) 首在绘制中"
        }
        return "本专曲目已全部画好"
    }

    enum CodingKeys: String, CodingKey {
        case ok
        case albumId = "album_id"
        case styleKey = "style_key"
        case styleLabel = "style_label"
        case queued
        case alreadyReady = "already_ready"
        case pending, remaining
        case totalTracks = "total_tracks"
        case error
    }

    init(
        ok: Bool? = true,
        albumId: String = "",
        styleKey: String = "",
        styleLabel: String = "",
        queued: Int = 0,
        alreadyReady: Int = 0,
        pending: Int = 0,
        remaining: Int = 0,
        totalTracks: Int = 0,
        error: String? = nil
    ) {
        self.ok = ok
        self.albumId = albumId
        self.styleKey = styleKey
        self.styleLabel = styleLabel
        self.queued = queued
        self.alreadyReady = alreadyReady
        self.pending = pending
        self.remaining = remaining
        self.totalTracks = totalTracks
        self.error = error
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.ok = try? c.decodeIfPresent(Bool.self, forKey: .ok)
        self.albumId = (try? c.decodeIfPresent(String.self, forKey: .albumId)) ?? ""
        self.styleKey = (try? c.decodeIfPresent(String.self, forKey: .styleKey)) ?? ""
        self.styleLabel = (try? c.decodeIfPresent(String.self, forKey: .styleLabel)) ?? ""
        self.queued = (try? c.decodeIfPresent(Int.self, forKey: .queued)) ?? 0
        self.alreadyReady = (try? c.decodeIfPresent(Int.self, forKey: .alreadyReady)) ?? 0
        self.pending = (try? c.decodeIfPresent(Int.self, forKey: .pending)) ?? 0
        self.remaining = (try? c.decodeIfPresent(Int.self, forKey: .remaining)) ?? 0
        self.totalTracks = (try? c.decodeIfPresent(Int.self, forKey: .totalTracks)) ?? 0
        self.error = try? c.decodeIfPresent(String.self, forKey: .error)
    }
}

// MARK: - Gallery Facets & Query

enum SongArtGalleryFilterMode: String, CaseIterable, Identifiable, Hashable, Sendable {
    case all = "all"
    case starred = "starred"
    case defects = "defects"
    case archived = "archived"

    var id: String { rawValue }

    var label: String {
        switch self {
        case .all: "全部"
        case .starred: "好评"
        case .defects: "已标畸形"
        case .archived: "已隐藏"
        }
    }
}

struct SongArtGalleryCounts: Decodable, Equatable, Sendable {
    let all: Int
    let starred: Int
    let defects: Int
    let archived: Int
    let landscape: Int
    let portrait: Int

    init(all: Int = 0, starred: Int = 0, defects: Int = 0, archived: Int = 0, landscape: Int = 0, portrait: Int = 0) {
        self.all = all
        self.starred = starred
        self.defects = defects
        self.archived = archived
        self.landscape = landscape
        self.portrait = portrait
    }

    enum CodingKeys: String, CodingKey { case all, starred, defects, archived, landscape, portrait }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.all = (try? c.decodeIfPresent(Int.self, forKey: .all)) ?? 0
        self.starred = (try? c.decodeIfPresent(Int.self, forKey: .starred)) ?? 0
        self.defects = (try? c.decodeIfPresent(Int.self, forKey: .defects)) ?? 0
        self.archived = (try? c.decodeIfPresent(Int.self, forKey: .archived)) ?? 0
        self.landscape = (try? c.decodeIfPresent(Int.self, forKey: .landscape)) ?? 0
        self.portrait = (try? c.decodeIfPresent(Int.self, forKey: .portrait)) ?? 0
    }
}

struct SongArtGalleryAlbumFacet: Decodable, Identifiable, Equatable, Sendable {
    let albumId: String
    let albumKey: String
    let album: String
    let artist: String
    let count: Int
    let coverThumb: String?
    let styleKey: String?
    let styleLabel: String?

    var id: String { albumKey.isEmpty ? albumId : albumKey }

    enum CodingKeys: String, CodingKey {
        case albumId = "album_id"
        case albumKey = "album_key"
        case album, artist, count
        case coverThumb = "cover_thumb"
        case styleKey = "style_key"
        case styleLabel = "style_label"
    }

    init(albumId: String = "", albumKey: String = "", album: String, artist: String = "", count: Int = 0,
         coverThumb: String? = nil, styleKey: String? = nil, styleLabel: String? = nil) {
        self.albumId = albumId
        self.albumKey = albumKey.isEmpty ? albumId : albumKey
        self.album = album
        self.artist = artist
        self.count = count
        self.coverThumb = coverThumb
        self.styleKey = styleKey
        self.styleLabel = styleLabel
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.albumId = (try? c.decodeIfPresent(String.self, forKey: .albumId)) ?? ""
        let key = (try? c.decodeIfPresent(String.self, forKey: .albumKey)) ?? ""
        self.albumKey = key.isEmpty ? self.albumId : key
        self.album = (try? c.decodeIfPresent(String.self, forKey: .album)) ?? ""
        self.artist = (try? c.decodeIfPresent(String.self, forKey: .artist)) ?? ""
        self.count = (try? c.decodeIfPresent(Int.self, forKey: .count)) ?? 0
        self.coverThumb = try? c.decodeIfPresent(String.self, forKey: .coverThumb)
        self.styleKey = try? c.decodeIfPresent(String.self, forKey: .styleKey)
        self.styleLabel = try? c.decodeIfPresent(String.self, forKey: .styleLabel)
    }
}

struct SongArtGalleryArtistFacet: Decodable, Identifiable, Equatable, Sendable {
    let artist: String
    let count: Int
    var id: String { artist }
}

struct SongArtGalleryStyleFacet: Decodable, Identifiable, Equatable, Sendable {
    let styleKey: String
    let styleLabel: String
    let count: Int
    var id: String { styleKey }

    enum CodingKeys: String, CodingKey {
        case styleKey = "style_key"
        case styleLabel = "style_label"
        case count
    }
}

struct SongArtGalleryFacets: Decodable, Equatable, Sendable {
    let counts: SongArtGalleryCounts
    let albums: [SongArtGalleryAlbumFacet]
    let artists: [SongArtGalleryArtistFacet]
    let styles: [SongArtGalleryStyleFacet]

    init(
        counts: SongArtGalleryCounts = SongArtGalleryCounts(),
        albums: [SongArtGalleryAlbumFacet] = [],
        artists: [SongArtGalleryArtistFacet] = [],
        styles: [SongArtGalleryStyleFacet] = []
    ) {
        self.counts = counts
        self.albums = albums
        self.artists = artists
        self.styles = styles
    }

    enum CodingKeys: String, CodingKey { case counts, albums, artists, styles }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.counts = (try? c.decodeIfPresent(SongArtGalleryCounts.self, forKey: .counts)) ?? SongArtGalleryCounts()
        self.albums = (try? c.decodeIfPresent([SongArtGalleryAlbumFacet].self, forKey: .albums)) ?? []
        self.artists = (try? c.decodeIfPresent([SongArtGalleryArtistFacet].self, forKey: .artists)) ?? []
        self.styles = (try? c.decodeIfPresent([SongArtGalleryStyleFacet].self, forKey: .styles)) ?? []
    }
}

struct SongArtGalleryQuery: Equatable, Sendable {
    var filter: String = "all"
    var orientation: String = ""
    var style: String = ""
    var albumID: String = ""
    var artist: String = ""
    var query: String = ""
    var limit: Int = 90
}

// MARK: - 7 Global Automation Rules Config

struct SongArtRulesConfig: Equatable, Sendable {
    var autoFavorites: Bool
    var autoAll: Bool
    var autoAfter: Int
    var everywhere: Bool
    var keep: Bool
    var moment: Bool
    var albumReuse: Bool

    init(
        autoFavorites: Bool = true,
        autoAll: Bool = false,
        autoAfter: Int = 10,
        everywhere: Bool = true,
        keep: Bool = false,
        moment: Bool = false,
        albumReuse: Bool = false
    ) {
        self.autoFavorites = autoFavorites
        self.autoAll = autoAll
        self.autoAfter = max(0, min(600, autoAfter))
        self.everywhere = everywhere
        self.keep = keep
        self.moment = moment
        self.albumReuse = albumReuse
    }

    init(from settings: SongArtSettingsResponse?) {
        self.init(
            autoFavorites: settings?.autoFavorites ?? true,
            autoAll: settings?.autoAll ?? false,
            autoAfter: settings?.autoAfter ?? 10,
            everywhere: settings?.everywhere ?? true,
            keep: settings?.keep ?? false,
            moment: settings?.moment ?? false,
            albumReuse: settings?.albumReuse ?? false
        )
    }

    func toPayload() -> [String: Any] {
        [
            "auto_favorites": autoFavorites,
            "auto_all": autoAll,
            "auto_after": max(0, min(600, autoAfter)),
            "everywhere": everywhere,
            "keep": keep,
            "moment": moment,
            "album_reuse": albumReuse
        ]
    }
}
