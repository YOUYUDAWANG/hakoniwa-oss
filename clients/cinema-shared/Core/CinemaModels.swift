import Foundation

// MARK: - 鉴权身份

struct CinemaMe: Codable, Equatable {
    var kind: String
    var name: String
    var scopes: [String]
    var isOwner: Bool { kind == "owner" }

    enum CodingKeys: String, CodingKey { case kind, name, scopes }
    init(kind: String = "owner", name: String = "", scopes: [String] = []) {
        self.kind = kind
        self.name = name
        self.scopes = scopes
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        kind = (try c.decodeIfPresent(String.self, forKey: .kind)) ?? "key"
        name = (try c.decodeIfPresent(String.self, forKey: .name)) ?? ""
        scopes = (try c.decodeIfPresent([String].self, forKey: .scopes)) ?? []
    }
}

// MARK: - 通用片库模型

struct CinemaProgress: Codable, Equatable, Hashable {
    var position: Double
    var duration: Double?
    var percent: Double
    var played: Bool

    enum CodingKeys: String, CodingKey { case position, duration, percent, played }
    init(position: Double = 0, duration: Double? = nil, percent: Double = 0, played: Bool = false) {
        self.position = position
        self.duration = duration
        self.percent = percent
        self.played = played
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        position = (try c.decodeIfPresent(Double.self, forKey: .position)) ?? 0
        duration = try c.decodeIfPresent(Double.self, forKey: .duration)
        percent = (try c.decodeIfPresent(Double.self, forKey: .percent)) ?? 0
        played = (try c.decodeIfPresent(Bool.self, forKey: .played)) ?? false
    }
}

struct CinemaSpecs: Codable, Equatable, Hashable {
    var resolution: String
    var video: String
    var hdr: String
    var audio: String
    var subs: [String]
    var sizeGb: Double?
    var badges: [String]

    enum CodingKeys: String, CodingKey { case resolution, video, hdr, audio, subs, sizeGb, badges }
    init(resolution: String = "", video: String = "", hdr: String = "", audio: String = "", subs: [String] = [], sizeGb: Double? = nil, badges: [String] = []) {
        self.resolution = resolution
        self.video = video
        self.hdr = hdr
        self.audio = audio
        self.subs = subs
        self.sizeGb = sizeGb
        self.badges = badges
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        resolution = (try c.decodeIfPresent(String.self, forKey: .resolution)) ?? ""
        video = (try c.decodeIfPresent(String.self, forKey: .video)) ?? ""
        hdr = (try c.decodeIfPresent(String.self, forKey: .hdr)) ?? ""
        audio = (try c.decodeIfPresent(String.self, forKey: .audio)) ?? ""
        subs = (try c.decodeIfPresent([String].self, forKey: .subs)) ?? []
        sizeGb = try c.decodeIfPresent(Double.self, forKey: .sizeGb)
        badges = (try c.decodeIfPresent([String].self, forKey: .badges)) ?? []
    }
}

struct CinemaEpisodeRating: Codable, Equatable, Hashable {
    var source: String
    var score: Double
    var votes: Int
    var imdbId: String?

    enum CodingKeys: String, CodingKey { case source, score, votes, imdbId }
    init(source: String = "imdb", score: Double, votes: Int, imdbId: String? = nil) {
        self.source = source
        self.score = score
        self.votes = votes
        self.imdbId = imdbId
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        source = (try c.decodeIfPresent(String.self, forKey: .source)) ?? "imdb"
        score = (try c.decodeIfPresent(Double.self, forKey: .score)) ?? 0
        votes = (try c.decodeIfPresent(Int.self, forKey: .votes)) ?? 0
        imdbId = try c.decodeIfPresent(String.self, forKey: .imdbId)
    }
}

struct CinemaEpisodeBuzz: Codable, Equatable, Hashable {
    var source: String
    var comments: Int
    var hot: Bool

    enum CodingKeys: String, CodingKey { case source, comments, hot }
    init(source: String = "bangumi", comments: Int, hot: Bool) {
        self.source = source
        self.comments = comments
        self.hot = hot
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        source = (try c.decodeIfPresent(String.self, forKey: .source)) ?? "bangumi"
        comments = (try c.decodeIfPresent(Int.self, forKey: .comments)) ?? 0
        hot = (try c.decodeIfPresent(Bool.self, forKey: .hot)) ?? false
    }
}

struct CinemaCard: Codable, Identifiable, Equatable, Hashable {
    var id: String
    var type: String
    var name: String
    var year: Int?
    var poster: String?
    var still: String?
    var backdrop: String?
    var logo: String?
    var overview: String
    var score: String?
    var imdbId: String?
    var douban: DoubanRating?
    var isAnime: Bool
    var epRating: CinemaEpisodeRating?
    var epBuzz: CinemaEpisodeBuzz?
    var genres: [String]
    var rating: Double?
    var progress: CinemaProgress
    var series: String?
    var seriesId: String?
    var season: Int?
    var episode: Int?
    var unplayed: Int?
    var kindLabel: String?
    var runtime: Int?
    var specs: CinemaSpecs?
    var label: String?

    var displayTitle: String {
        if type == "Episode", let series, !series.isEmpty {
            return series
        }
        return name
    }

    var episodeCode: String? {
        guard type == "Episode" else { return nil }
        if let s = season, let e = episode {
            return String(format: "S%02dE%02d", s, e)
        }
        if let e = episode {
            return "第 \(e) 集"
        }
        return nil
    }

    var subtitleLine: String {
        if type == "Episode" {
            let parts = [episodeCode, name.isEmpty ? nil : name].compactMap { $0 }
            return parts.joined(separator: " · ")
        }
        var parts: [String] = []
        if let year { parts.append(String(year)) }
        if let displayScore { parts.append(displayScore) }
        if !genres.isEmpty { parts.append(genres.prefix(2).joined(separator: " / ")) }
        return parts.joined(separator: " · ")
    }

    /// 剩余观看分钟数文案（用于继续观看剧照卡片与顶部大剧照）
    var remainText: String? {
        guard !progress.played, progress.position > 10 else { return nil }
        let totalDur: Double? = {
            if let d = progress.duration, d > 0 { return d }
            if let rt = runtime, rt > 0 { return Double(rt) }
            return nil
        }()
        guard let dur = totalDur, dur > progress.position else { return nil }
        let remainMin = max(1, Int(round((dur - progress.position) / 60.0)))
        if remainMin >= 60 {
            let h = remainMin / 60
            let m = remainMin % 60
            return m > 0 ? "剩 \(h) 小时 \(m) 分" : "剩 \(h) 小时"
        }
        return "剩 \(remainMin) 分钟"
    }

    /// 如果卡片是单集，点击进详情时优先打开所属剧集（播放键则直接播这一集）
    var detailTargetID: String {
        if type == "Episode", let sid = seriesId, !sid.isEmpty { return sid }
        return id
    }

    enum CodingKeys: String, CodingKey {
        case id, type, name, year, poster, still, backdrop, logo, overview, score, imdbId, douban, isAnime, epRating, epBuzz, genres, rating, progress
        case series, seriesId, season, episode, unplayed, kindLabel, runtime, specs, label
    }

    init(
        id: String, type: String = "Movie", name: String, year: Int? = nil,
        poster: String? = nil, still: String? = nil, backdrop: String? = nil, logo: String? = nil,
        overview: String = "", score: String? = nil, isAnime: Bool = false,
        epRating: CinemaEpisodeRating? = nil, epBuzz: CinemaEpisodeBuzz? = nil,
        genres: [String] = [], rating: Double? = nil,
        progress: CinemaProgress = CinemaProgress(), series: String? = nil, seriesId: String? = nil,
        season: Int? = nil, episode: Int? = nil, unplayed: Int? = nil, kindLabel: String? = nil,
        runtime: Int? = nil, specs: CinemaSpecs? = nil, label: String? = nil
    ) {
        self.id = id; self.type = type; self.name = name; self.year = year
        self.poster = poster; self.still = still; self.backdrop = backdrop; self.logo = logo
        self.overview = overview; self.score = score; self.isAnime = isAnime
        self.epRating = epRating; self.epBuzz = epBuzz; self.genres = genres; self.rating = rating
        self.progress = progress; self.series = series; self.seriesId = seriesId
        self.season = season; self.episode = episode; self.unplayed = unplayed; self.kindLabel = kindLabel
        self.runtime = runtime; self.specs = specs; self.label = label
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try c.decodeIfPresent(String.self, forKey: .id)) ?? ""
        type = (try c.decodeIfPresent(String.self, forKey: .type)) ?? "Movie"
        name = (try c.decodeIfPresent(String.self, forKey: .name)) ?? ""
        year = try c.decodeIfPresent(Int.self, forKey: .year)
        poster = try c.decodeIfPresent(String.self, forKey: .poster)
        still = try c.decodeIfPresent(String.self, forKey: .still)
        backdrop = try c.decodeIfPresent(String.self, forKey: .backdrop)
        logo = try c.decodeIfPresent(String.self, forKey: .logo)
        overview = (try c.decodeIfPresent(String.self, forKey: .overview)) ?? ""
        score = try c.decodeIfPresent(String.self, forKey: .score)
        imdbId = try c.decodeIfPresent(String.self, forKey: .imdbId)
        douban = try c.decodeIfPresent(DoubanRating.self, forKey: .douban)
        isAnime = (try c.decodeIfPresent(Bool.self, forKey: .isAnime)) ?? false
        epRating = try c.decodeIfPresent(CinemaEpisodeRating.self, forKey: .epRating)
        epBuzz = try c.decodeIfPresent(CinemaEpisodeBuzz.self, forKey: .epBuzz)
        genres = (try c.decodeIfPresent([String].self, forKey: .genres)) ?? []
        rating = try c.decodeIfPresent(Double.self, forKey: .rating)
        progress = (try c.decodeIfPresent(CinemaProgress.self, forKey: .progress)) ?? CinemaProgress()
        series = try c.decodeIfPresent(String.self, forKey: .series)
        seriesId = try c.decodeIfPresent(String.self, forKey: .seriesId)
        season = try c.decodeIfPresent(Int.self, forKey: .season)
        episode = try c.decodeIfPresent(Int.self, forKey: .episode)
        unplayed = try c.decodeIfPresent(Int.self, forKey: .unplayed)
        kindLabel = try c.decodeIfPresent(String.self, forKey: .kindLabel)
        runtime = try c.decodeIfPresent(Int.self, forKey: .runtime)
        specs = try c.decodeIfPresent(CinemaSpecs.self, forKey: .specs)
        label = try c.decodeIfPresent(String.self, forKey: .label)
    }
}

struct CinemaLibraryView: Codable, Identifiable, Equatable, Hashable {
    var id: String
    var name: String
    var kind: String
}

struct CinemaHomeResponse: Codable, Equatable {
    var connected: Bool
    var detail: String?
    var user: String?
    var views: [CinemaLibraryView]
    var continueItems: [CinemaCard]

    enum CodingKeys: String, CodingKey {
        case connected, detail, user, views
        case continueItems = "continue"
    }

    init(connected: Bool = true, detail: String? = nil, user: String? = nil, views: [CinemaLibraryView] = [], continueItems: [CinemaCard] = []) {
        self.connected = connected
        self.detail = detail
        self.user = user
        self.views = views
        self.continueItems = continueItems
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        connected = (try c.decodeIfPresent(Bool.self, forKey: .connected)) ?? false
        detail = try c.decodeIfPresent(String.self, forKey: .detail)
        user = try c.decodeIfPresent(String.self, forKey: .user)
        views = (try c.decodeIfPresent([CinemaLibraryView].self, forKey: .views)) ?? []
        continueItems = (try c.decodeIfPresent([CinemaCard].self, forKey: .continueItems)) ?? []
    }
}

struct CinemaLibraryPage: Decodable, Equatable {
    var items: [CinemaCard]
    var total: Int
    var offset: Int

    enum CodingKeys: String, CodingKey { case items, total, offset }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        items = (try c.decodeIfPresent([CinemaCard].self, forKey: .items)) ?? []
        total = (try c.decodeIfPresent(Int.self, forKey: .total)) ?? 0
        offset = (try c.decodeIfPresent(Int.self, forKey: .offset)) ?? 0
    }
}

struct CinemaGenresResponse: Decodable {
    var genres: [String]
}

struct CinemaSearchResponse: Decodable {
    var items: [CinemaCard]
    var related: Bool?
}

// MARK: - 详情页 & 选集

struct CinemaSeason: Decodable, Identifiable, Equatable, Hashable {
    var id: String
    var name: String
    var index: Int?
    var unplayed: Int?
}

struct CinemaSubtitleMeta: Decodable, Equatable, Hashable {
    var index: Int
    var label: String
    var lang: String
    var zh: Bool
    var isDefault: Bool
    var forced: Bool
    var codec: String
    var external: Bool

    enum CodingKeys: String, CodingKey {
        case index, label, lang, zh, forced, codec, external
        case isDefault = "default"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        index = (try c.decodeIfPresent(Int.self, forKey: .index)) ?? 0
        label = (try c.decodeIfPresent(String.self, forKey: .label)) ?? "字幕"
        lang = (try c.decodeIfPresent(String.self, forKey: .lang)) ?? ""
        zh = (try c.decodeIfPresent(Bool.self, forKey: .zh)) ?? false
        isDefault = (try c.decodeIfPresent(Bool.self, forKey: .isDefault)) ?? false
        forced = (try c.decodeIfPresent(Bool.self, forKey: .forced)) ?? false
        codec = (try c.decodeIfPresent(String.self, forKey: .codec)) ?? "srt"
        external = (try c.decodeIfPresent(Bool.self, forKey: .external)) ?? false
    }
}

struct CinemaVersionMeta: Decodable, Identifiable, Equatable, Hashable {
    var id: String
    var name: String
    var label: String
    var sizeGb: Double?
    var playable: Bool?
    var selected: Bool
    var specs: CinemaSpecs?
}

struct CinemaItemDetail: Decodable, Identifiable, Equatable {
    var id: String
    var type: String
    var name: String
    var original: String
    var year: Int?
    var poster: String?
    var backdrop: String?
    var logo: String?
    var overview: String
    var score: String?
    var imdbId: String?
    var douban: DoubanRating?
    var isAnime: Bool
    var genres: [String]
    var rating: Double?
    var official: String?
    var tagline: String?
    var runtime: Int?
    var people: [String]
    var kindLabel: String?
    var tmdbId: String?
    var childCount: Int?
    var playable: Bool?
    var why: String?
    var imageSubsOnly: Bool?
    var progress: CinemaProgress
    var unplayed: Int?
    var seasons: [CinemaSeason]
    var seasonId: String?
    var episodes: [CinemaCard]
    var next: CinemaCard?
    var specs: CinemaSpecs?
    var versions: [CinemaVersionMeta]
    var subtitles: [CinemaSubtitleMeta]

    enum CodingKeys: String, CodingKey {
        case id, type, name, original, year, poster, backdrop, logo, overview, score, imdbId, douban, isAnime, genres, rating
        case official, tagline, runtime, people, kindLabel, tmdbId, childCount, playable, why, imageSubsOnly
        case progress, unplayed, seasons, seasonId, episodes, next, specs, versions, subtitles
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try c.decodeIfPresent(String.self, forKey: .id)) ?? ""
        type = (try c.decodeIfPresent(String.self, forKey: .type)) ?? "Movie"
        name = (try c.decodeIfPresent(String.self, forKey: .name)) ?? ""
        original = (try c.decodeIfPresent(String.self, forKey: .original)) ?? ""
        year = try c.decodeIfPresent(Int.self, forKey: .year)
        poster = try c.decodeIfPresent(String.self, forKey: .poster)
        backdrop = try c.decodeIfPresent(String.self, forKey: .backdrop)
        logo = try c.decodeIfPresent(String.self, forKey: .logo)
        overview = (try c.decodeIfPresent(String.self, forKey: .overview)) ?? ""
        score = try c.decodeIfPresent(String.self, forKey: .score)
        imdbId = try c.decodeIfPresent(String.self, forKey: .imdbId)
        douban = try c.decodeIfPresent(DoubanRating.self, forKey: .douban)
        isAnime = (try c.decodeIfPresent(Bool.self, forKey: .isAnime)) ?? false
        genres = (try c.decodeIfPresent([String].self, forKey: .genres)) ?? []
        rating = try c.decodeIfPresent(Double.self, forKey: .rating)
        official = try c.decodeIfPresent(String.self, forKey: .official)
        tagline = try c.decodeIfPresent(String.self, forKey: .tagline)
        runtime = try c.decodeIfPresent(Int.self, forKey: .runtime)
        people = (try c.decodeIfPresent([String].self, forKey: .people)) ?? []
        kindLabel = try c.decodeIfPresent(String.self, forKey: .kindLabel)
        tmdbId = try c.decodeIfPresent(String.self, forKey: .tmdbId)
        childCount = try c.decodeIfPresent(Int.self, forKey: .childCount)
        playable = try c.decodeIfPresent(Bool.self, forKey: .playable)
        why = try c.decodeIfPresent(String.self, forKey: .why)
        imageSubsOnly = try c.decodeIfPresent(Bool.self, forKey: .imageSubsOnly)
        progress = (try c.decodeIfPresent(CinemaProgress.self, forKey: .progress)) ?? CinemaProgress()
        unplayed = try c.decodeIfPresent(Int.self, forKey: .unplayed)
        seasons = (try c.decodeIfPresent([CinemaSeason].self, forKey: .seasons)) ?? []
        seasonId = try c.decodeIfPresent(String.self, forKey: .seasonId)
        episodes = (try c.decodeIfPresent([CinemaCard].self, forKey: .episodes)) ?? []
        next = try c.decodeIfPresent(CinemaCard.self, forKey: .next)
        specs = try c.decodeIfPresent(CinemaSpecs.self, forKey: .specs)
        versions = (try c.decodeIfPresent([CinemaVersionMeta].self, forKey: .versions)) ?? []
        subtitles = (try c.decodeIfPresent([CinemaSubtitleMeta].self, forKey: .subtitles)) ?? []
    }
}

struct CinemaEpisodesResponse: Decodable {
    var episodes: [CinemaCard]
}

// MARK: - 播放契约（/api/cinema/play/{id}）

struct CinemaAdjacentRef: Decodable, Equatable {
    var id: String
    var label: String
}

struct CinemaPlayEpisode: Decodable, Equatable {
    var id: String
    var season: Int?
    var episode: Int?
    var name: String
    var label: String
    var still: String?
    var runtime: Int?
    var progress: CinemaProgress
    var epRating: CinemaEpisodeRating?
}

struct CinemaChapterDTO: Decodable, Equatable {
    var name: String
    var start: Double
    var marker: String?

    enum CodingKeys: String, CodingKey { case name, start, marker }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = (try c.decodeIfPresent(String.self, forKey: .name)) ?? ""
        start = (try c.decodeIfPresent(Double.self, forKey: .start)) ?? 0
        marker = try c.decodeIfPresent(String.self, forKey: .marker)
    }
}

struct CinemaIntroDTO: Decodable, Equatable {
    var start: Double?
    var end: Double?
    var outro: Double?
    var source: String?
}

struct CinemaSeriesPrefsDTO: Decodable, Equatable {
    var dmSource: String?
    var dmOffset: Double?
    var dmOn: Bool?
    var audioLang: String?
    var subLang: String?
    var secSubLang: String?
    var anime4k: String?
    var epSubOffsets: [String: Double]?
}

struct CinemaPlayInfo: Decodable, Equatable {
    var id: String
    var label: String
    var name: String
    var type: String
    var seriesId: String
    var seriesName: String
    var season: Int?
    var episode: Int?
    var seasonId: String
    var source: String
    var container: String
    var playable: Bool?
    var why: String
    var originalLanguage: String?
    var dvProfile: Int?
    var imageSubsOnly: Bool?
    var videoCut: String?
    var videoCutLabel: String?
    var cutGapSec: Double?
    var subtitles: [CinemaSubtitleMeta]
    var chapters: [CinemaChapterDTO]
    var specs: CinemaSpecs?
    var versions: [CinemaVersionMeta]
    var start: Double
    var duration: Double?
    var external: String?
    var backdrop: String?
    var prev: CinemaAdjacentRef?
    var next: CinemaAdjacentRef?
    var episodes: [CinemaPlayEpisode]
    var intro: CinemaIntroDTO?
    var seriesPrefs: CinemaSeriesPrefsDTO?

    enum CodingKeys: String, CodingKey {
        case id, label, name, type, seriesId, seriesName, season, episode, seasonId
        case source, container, playable, why, originalLanguage, dvProfile, imageSubsOnly, videoCut, videoCutLabel, cutGapSec
        case subtitles, chapters, specs, versions, start, duration, external, backdrop, prev, next, episodes, intro, seriesPrefs
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try c.decodeIfPresent(String.self, forKey: .id)) ?? ""
        label = (try c.decodeIfPresent(String.self, forKey: .label)) ?? ""
        name = (try c.decodeIfPresent(String.self, forKey: .name)) ?? ""
        type = (try c.decodeIfPresent(String.self, forKey: .type)) ?? "Movie"
        seriesId = (try c.decodeIfPresent(String.self, forKey: .seriesId)) ?? ""
        seriesName = (try c.decodeIfPresent(String.self, forKey: .seriesName)) ?? ""
        season = try c.decodeIfPresent(Int.self, forKey: .season)
        episode = try c.decodeIfPresent(Int.self, forKey: .episode)
        seasonId = (try c.decodeIfPresent(String.self, forKey: .seasonId)) ?? ""
        source = (try c.decodeIfPresent(String.self, forKey: .source)) ?? ""
        container = (try c.decodeIfPresent(String.self, forKey: .container)) ?? "mkv"
        playable = try c.decodeIfPresent(Bool.self, forKey: .playable)
        why = (try c.decodeIfPresent(String.self, forKey: .why)) ?? ""
        originalLanguage = try c.decodeIfPresent(String.self, forKey: .originalLanguage)
        dvProfile = try c.decodeIfPresent(Int.self, forKey: .dvProfile)
        imageSubsOnly = try c.decodeIfPresent(Bool.self, forKey: .imageSubsOnly)
        videoCut = try c.decodeIfPresent(String.self, forKey: .videoCut)
        videoCutLabel = try c.decodeIfPresent(String.self, forKey: .videoCutLabel)
        cutGapSec = try c.decodeIfPresent(Double.self, forKey: .cutGapSec)
        subtitles = (try c.decodeIfPresent([CinemaSubtitleMeta].self, forKey: .subtitles)) ?? []
        chapters = (try c.decodeIfPresent([CinemaChapterDTO].self, forKey: .chapters)) ?? []
        specs = try c.decodeIfPresent(CinemaSpecs.self, forKey: .specs)
        versions = (try c.decodeIfPresent([CinemaVersionMeta].self, forKey: .versions)) ?? []
        start = (try c.decodeIfPresent(Double.self, forKey: .start)) ?? 0
        duration = try c.decodeIfPresent(Double.self, forKey: .duration)
        external = try c.decodeIfPresent(String.self, forKey: .external)
        backdrop = try c.decodeIfPresent(String.self, forKey: .backdrop)
        prev = try c.decodeIfPresent(CinemaAdjacentRef.self, forKey: .prev)
        next = try c.decodeIfPresent(CinemaAdjacentRef.self, forKey: .next)
        episodes = (try c.decodeIfPresent([CinemaPlayEpisode].self, forKey: .episodes)) ?? []
        intro = try c.decodeIfPresent(CinemaIntroDTO.self, forKey: .intro)
        seriesPrefs = try c.decodeIfPresent(CinemaSeriesPrefsDTO.self, forKey: .seriesPrefs)
    }
}

// MARK: - 字幕 & 弹幕

struct CinemaSubSearchItemDTO: Decodable, Identifiable, Equatable {
    var id: String
    var name: String
    var provider: String
    var format: String
    var lang: String
    var matchNote: String?

    enum CodingKeys: String, CodingKey { case id, name, provider, format, lang, matchNote }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try c.decodeIfPresent(String.self, forKey: .id)) ?? ""
        name = (try c.decodeIfPresent(String.self, forKey: .name)) ?? "字幕"
        provider = (try c.decodeIfPresent(String.self, forKey: .provider)) ?? ""
        format = (try c.decodeIfPresent(String.self, forKey: .format)) ?? ""
        lang = (try c.decodeIfPresent(String.self, forKey: .lang)) ?? ""
        matchNote = try c.decodeIfPresent(String.self, forKey: .matchNote)
    }
}

struct CinemaSubSearchResponse: Decodable {
    var items: [CinemaSubSearchItemDTO]
    var lang: String?
    var contextHint: String?

    enum CodingKeys: String, CodingKey { case items, lang, contextHint }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        items = (try c.decodeIfPresent([CinemaSubSearchItemDTO].self, forKey: .items)) ?? []
        lang = try c.decodeIfPresent(String.self, forKey: .lang)
        contextHint = try c.decodeIfPresent(String.self, forKey: .contextHint)
    }
}

struct CinemaSubDownloadResponse: Decodable {
    var ok: Bool?
    var source: String?
    var subtitles: [CinemaSubtitleMeta]

    enum CodingKeys: String, CodingKey { case ok, source, subtitles }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = try c.decodeIfPresent(Bool.self, forKey: .ok)
        source = try c.decodeIfPresent(String.self, forKey: .source)
        subtitles = (try c.decodeIfPresent([CinemaSubtitleMeta].self, forKey: .subtitles)) ?? []
    }
}

struct CinemaDanmakuItemDTO: Decodable {
    var t: Double
    var m: Int
    var c: String
    var s: String

    enum CodingKeys: String, CodingKey { case t, m, c, s }
    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        t = (try container.decodeIfPresent(Double.self, forKey: .t)) ?? 0
        m = (try container.decodeIfPresent(Int.self, forKey: .m)) ?? 1
        c = (try container.decodeIfPresent(String.self, forKey: .c)) ?? "#ffffff"
        s = (try container.decodeIfPresent(String.self, forKey: .s)) ?? ""
    }
}

struct CinemaDanmakuCandidateDTO: Decodable {
    var sourceKey: String
    var sourceTag: String
    var title: String
    var danmakuCount: Int
    var duration: Int

    enum CodingKeys: String, CodingKey { case sourceKey, sourceTag, title, danmakuCount, duration }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        sourceKey = (try c.decodeIfPresent(String.self, forKey: .sourceKey)) ?? ""
        sourceTag = (try c.decodeIfPresent(String.self, forKey: .sourceTag)) ?? "B站"
        title = (try c.decodeIfPresent(String.self, forKey: .title)) ?? sourceKey
        danmakuCount = (try c.decodeIfPresent(Int.self, forKey: .danmakuCount)) ?? 0
        duration = (try c.decodeIfPresent(Int.self, forKey: .duration)) ?? 0
    }
}

struct CinemaDanmakuResponse: Decodable {
    var ok: Bool
    var items: [CinemaDanmakuItemDTO]
    var totalCount: Int
    var matchedTitle: String
    var episodeTitle: String
    var sourceKey: String
    var candidates: [CinemaDanmakuCandidateDTO]
    var error: String?

    enum CodingKeys: String, CodingKey {
        case ok, items, totalCount, matchedTitle, episodeTitle, sourceKey, candidates, error
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try c.decodeIfPresent(Bool.self, forKey: .ok)) ?? false
        items = (try c.decodeIfPresent([CinemaDanmakuItemDTO].self, forKey: .items)) ?? []
        totalCount = (try c.decodeIfPresent(Int.self, forKey: .totalCount)) ?? items.count
        matchedTitle = (try c.decodeIfPresent(String.self, forKey: .matchedTitle)) ?? ""
        episodeTitle = (try c.decodeIfPresent(String.self, forKey: .episodeTitle)) ?? ""
        sourceKey = (try c.decodeIfPresent(String.self, forKey: .sourceKey)) ?? ""
        candidates = (try c.decodeIfPresent([CinemaDanmakuCandidateDTO].self, forKey: .candidates)) ?? []
        error = try c.decodeIfPresent(String.self, forKey: .error)
    }
}

// MARK: - 追番放送表（/api/cinema/schedule）

struct CinemaScheduleItem: Codable, Identifiable, Equatable, Hashable {
    var bgmId: Int?
    var name: String
    var nameJp: String
    var airDate: String
    var score: Double?
    var poster: String?
    var weekdayId: Int?
    var weekdayLabel: String?
    var inLibrary: Bool
    var embyId: String
    var unplayed: Int?
    var subscribed: Bool

    var id: String {
        if let bgmId { return "bgm-\(bgmId)-\(name)" }
        return "sub-\(name)"
    }

    /// 兼容旧称呼
    var cover: String? { poster }

    private enum LegacyKey: String, CodingKey { case cover }
    enum CodingKeys: String, CodingKey {
        case bgmId, name, nameJp, airDate, score, poster
        case weekdayId, weekdayLabel, inLibrary, embyId, unplayed, subscribed
    }
    init(
        bgmId: Int? = nil, name: String, nameJp: String = "", airDate: String = "", score: Double? = nil,
        poster: String? = nil, weekdayId: Int? = nil, weekdayLabel: String? = nil,
        inLibrary: Bool = false, embyId: String = "", unplayed: Int? = nil, subscribed: Bool = false
    ) {
        self.bgmId = bgmId; self.name = name; self.nameJp = nameJp; self.airDate = airDate
        self.score = score; self.poster = poster; self.weekdayId = weekdayId; self.weekdayLabel = weekdayLabel
        self.inLibrary = inLibrary; self.embyId = embyId; self.unplayed = unplayed; self.subscribed = subscribed
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        if let v = try? c.decodeIfPresent(Int.self, forKey: .bgmId) {
            bgmId = v
        } else if let s = try? c.decodeIfPresent(String.self, forKey: .bgmId) {
            bgmId = Int(s)
        } else {
            bgmId = nil
        }
        name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? ""
        nameJp = (try? c.decodeIfPresent(String.self, forKey: .nameJp)) ?? ""
        airDate = (try? c.decodeIfPresent(String.self, forKey: .airDate)) ?? ""
        if let v = try? c.decodeIfPresent(Double.self, forKey: .score) {
            score = v
        } else if let s = try? c.decodeIfPresent(String.self, forKey: .score) {
            score = Double(s)
        } else {
            score = nil
        }
        let p = try? c.decodeIfPresent(String.self, forKey: .poster)
        let cv = try? decoder.container(keyedBy: LegacyKey.self).decodeIfPresent(String.self, forKey: .cover)
        poster = (p?.isEmpty == false ? p : nil) ?? (cv?.isEmpty == false ? cv : nil)
        if let v = try? c.decodeIfPresent(Int.self, forKey: .weekdayId) {
            weekdayId = v
        } else if let s = try? c.decodeIfPresent(String.self, forKey: .weekdayId) {
            weekdayId = Int(s)
        } else {
            weekdayId = nil
        }
        weekdayLabel = try? c.decodeIfPresent(String.self, forKey: .weekdayLabel)
        inLibrary = (try? c.decodeIfPresent(Bool.self, forKey: .inLibrary)) ?? false
        if let s = try? c.decodeIfPresent(String.self, forKey: .embyId) {
            embyId = s
        } else if let n = try? c.decodeIfPresent(Int.self, forKey: .embyId) {
            embyId = String(n)
        } else {
            embyId = ""
        }
        if let v = try? c.decodeIfPresent(Int.self, forKey: .unplayed) {
            unplayed = v
        } else if let s = try? c.decodeIfPresent(String.self, forKey: .unplayed) {
            unplayed = Int(s)
        } else {
            unplayed = nil
        }
        subscribed = (try? c.decodeIfPresent(Bool.self, forKey: .subscribed)) ?? false
    }
}

struct CinemaScheduleDay: Codable, Identifiable, Equatable {
    var id: Int
    var label: String
    var items: [CinemaScheduleItem]

    enum CodingKeys: String, CodingKey { case id, label, items }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try c.decodeIfPresent(Int.self, forKey: .id)) ?? 0
        label = (try c.decodeIfPresent(String.self, forKey: .label)) ?? ""
        items = (try c.decodeIfPresent([CinemaScheduleItem].self, forKey: .items)) ?? []
    }
}

struct CinemaScheduleResponse: Codable, Equatable {
    var ok: Bool
    var error: String?
    var embySynced: Bool
    var subsSynced: Bool
    var days: [CinemaScheduleDay]
    var following: [CinemaScheduleItem]

    enum CodingKeys: String, CodingKey { case ok, error, embySynced, subsSynced, days, following }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try c.decodeIfPresent(Bool.self, forKey: .ok)) ?? false
        error = try c.decodeIfPresent(String.self, forKey: .error)
        embySynced = (try c.decodeIfPresent(Bool.self, forKey: .embySynced)) ?? false
        subsSynced = (try c.decodeIfPresent(Bool.self, forKey: .subsSynced)) ?? false
        days = (try c.decodeIfPresent([CinemaScheduleDay].self, forKey: .days)) ?? []
        following = (try c.decodeIfPresent([CinemaScheduleItem].self, forKey: .following)) ?? []
    }
}

// MARK: - 找片入库（/api/cinema/media/*）

struct CinemaMediaCandidateSpecs: Decodable, Equatable {
    var resolution: String?
    var sourceType: String?
    var hdr: String?
    var subs: String?
    var hasZhSub: Bool?
    var pack: Bool?
    var seeders: Int?
    var deadSeed: Bool?
    var compatNote: String?
    var badges: [String]

    enum CodingKeys: String, CodingKey {
        case resolution, sourceType, hdr, subs, hasZhSub, pack, seeders, deadSeed, compatNote, badges
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        resolution = try c.decodeIfPresent(String.self, forKey: .resolution)
        sourceType = try c.decodeIfPresent(String.self, forKey: .sourceType)
        hdr = try c.decodeIfPresent(String.self, forKey: .hdr)
        subs = try c.decodeIfPresent(String.self, forKey: .subs)
        hasZhSub = try c.decodeIfPresent(Bool.self, forKey: .hasZhSub)
        pack = try c.decodeIfPresent(Bool.self, forKey: .pack)
        seeders = try c.decodeIfPresent(Int.self, forKey: .seeders)
        deadSeed = try c.decodeIfPresent(Bool.self, forKey: .deadSeed)
        compatNote = try c.decodeIfPresent(String.self, forKey: .compatNote)
        badges = (try c.decodeIfPresent([String].self, forKey: .badges)) ?? []
    }
}

struct CinemaMediaCandidate: Decodable, Identifiable, Equatable {
    var pick: Int
    var recommended: Bool
    var kind: String
    var title: String
    var episode: String?
    var size: String?
    var date: String?
    var channel: String?
    var specs: CinemaMediaCandidateSpecs?

    var id: String { "\(pick)-\(title)" }

    enum CodingKeys: String, CodingKey {
        case pick, recommended, kind, title, episode, size, date, channel, specs
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        pick = (try c.decodeIfPresent(Int.self, forKey: .pick)) ?? 1
        recommended = (try c.decodeIfPresent(Bool.self, forKey: .recommended)) ?? false
        kind = (try c.decodeIfPresent(String.self, forKey: .kind)) ?? ""
        title = (try c.decodeIfPresent(String.self, forKey: .title)) ?? "资源条目"
        episode = try c.decodeIfPresent(String.self, forKey: .episode)
        size = try c.decodeIfPresent(String.self, forKey: .size)
        date = try c.decodeIfPresent(String.self, forKey: .date)
        channel = try c.decodeIfPresent(String.self, forKey: .channel)
        specs = try c.decodeIfPresent(CinemaMediaCandidateSpecs.self, forKey: .specs)
    }
}

struct CinemaMediaSourcesResponse: Decodable, Equatable {
    var ok: Bool
    var query: String
    var found: Int
    var candidates: [CinemaMediaCandidate]
    var tradeoffHint: String
    var hint: String
    var error: String?

    enum CodingKeys: String, CodingKey {
        case ok, query, found, candidates, tradeoffHint, hint, error
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try c.decodeIfPresent(Bool.self, forKey: .ok)) ?? false
        query = (try c.decodeIfPresent(String.self, forKey: .query)) ?? ""
        found = (try c.decodeIfPresent(Int.self, forKey: .found)) ?? 0
        candidates = (try c.decodeIfPresent([CinemaMediaCandidate].self, forKey: .candidates)) ?? []
        tradeoffHint = (try c.decodeIfPresent(String.self, forKey: .tradeoffHint)) ?? ""
        hint = (try c.decodeIfPresent(String.self, forKey: .hint)) ?? ""
        error = try c.decodeIfPresent(String.self, forKey: .error)
    }
}

struct CinemaMediaResolveResponse: Decodable, Equatable {
    var ok: Bool
    var inputKind: String?
    var linkType: String?
    var title: String?
    var query: String?
    var inLibrary: Bool?
    var message: String?
    var hint: String?
    var error: String?
    var sourcesPreview: CinemaMediaSourcesResponse?

    enum CodingKeys: String, CodingKey {
        case ok, inputKind, linkType, title, query, inLibrary, message, hint, error, sourcesPreview
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try c.decodeIfPresent(Bool.self, forKey: .ok)) ?? false
        inputKind = try c.decodeIfPresent(String.self, forKey: .inputKind)
        linkType = try c.decodeIfPresent(String.self, forKey: .linkType)
        title = try c.decodeIfPresent(String.self, forKey: .title)
        query = try c.decodeIfPresent(String.self, forKey: .query)
        inLibrary = try c.decodeIfPresent(Bool.self, forKey: .inLibrary)
        message = try c.decodeIfPresent(String.self, forKey: .message)
        hint = try c.decodeIfPresent(String.self, forKey: .hint)
        error = try c.decodeIfPresent(String.self, forKey: .error)
        sourcesPreview = try c.decodeIfPresent(CinemaMediaSourcesResponse.self, forKey: .sourcesPreview)
    }
}

struct CinemaMediaJob: Decodable, Identifiable, Equatable {
    var id: Int
    var title: String
    var status: String
    var statusLabel: String?
    var kind: String?
    var message: String?
    var embyId: String?
    var embyType: String?
    var episode: Int?
    var tmdbId: String?
    var createdAt: String?

    enum CodingKeys: String, CodingKey {
        case id, title, status, statusLabel, kind, message, embyId, embyType, episode, tmdbId, createdAt
    }
    init(
        id: Int, title: String, status: String, statusLabel: String? = nil, kind: String? = nil,
        message: String? = nil, embyId: String? = nil, embyType: String? = nil, episode: Int? = nil,
        tmdbId: String? = nil, createdAt: String? = nil
    ) {
        self.id = id; self.title = title; self.status = status; self.statusLabel = statusLabel
        self.kind = kind; self.message = message; self.embyId = embyId; self.embyType = embyType
        self.episode = episode; self.tmdbId = tmdbId; self.createdAt = createdAt
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try c.decodeIfPresent(Int.self, forKey: .id)) ?? 0
        title = (try c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        status = (try c.decodeIfPresent(String.self, forKey: .status)) ?? ""
        statusLabel = try c.decodeIfPresent(String.self, forKey: .statusLabel)
        kind = try c.decodeIfPresent(String.self, forKey: .kind)
        message = try c.decodeIfPresent(String.self, forKey: .message)
        embyId = try c.decodeIfPresent(String.self, forKey: .embyId)
        embyType = try c.decodeIfPresent(String.self, forKey: .embyType)
        episode = try c.decodeIfPresent(Int.self, forKey: .episode)
        if let s = try? c.decodeIfPresent(String.self, forKey: .tmdbId) {
            tmdbId = s
        } else if let n = try? c.decodeIfPresent(Int.self, forKey: .tmdbId) {
            tmdbId = String(n)
        } else {
            tmdbId = nil
        }
        createdAt = try c.decodeIfPresent(String.self, forKey: .createdAt)
    }
}

struct CinemaMediaJobsRefreshDetail: Decodable, Equatable {
    var id: Int?
    var title: String?
    var status: String?
    var tmdbId: String?
    var verified: Bool?
    var recognized: Bool?
    var skippedGeneric: Bool?
    var error: String?

    enum CodingKeys: String, CodingKey {
        case id, title, status, tmdbId, verified, recognized, skippedGeneric, error
    }
    init(
        id: Int? = nil, title: String? = nil, status: String? = nil, tmdbId: String? = nil,
        verified: Bool? = nil, recognized: Bool? = nil, skippedGeneric: Bool? = nil, error: String? = nil
    ) {
        self.id = id; self.title = title; self.status = status; self.tmdbId = tmdbId
        self.verified = verified; self.recognized = recognized; self.skippedGeneric = skippedGeneric; self.error = error
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decodeIfPresent(Int.self, forKey: .id)
        title = try c.decodeIfPresent(String.self, forKey: .title)
        status = try c.decodeIfPresent(String.self, forKey: .status)
        if let s = try? c.decodeIfPresent(String.self, forKey: .tmdbId) {
            tmdbId = s
        } else if let n = try? c.decodeIfPresent(Int.self, forKey: .tmdbId) {
            tmdbId = String(n)
        } else {
            tmdbId = nil
        }
        verified = try c.decodeIfPresent(Bool.self, forKey: .verified)
        recognized = try c.decodeIfPresent(Bool.self, forKey: .recognized)
        skippedGeneric = try c.decodeIfPresent(Bool.self, forKey: .skippedGeneric)
        error = try c.decodeIfPresent(String.self, forKey: .error)
    }
}

struct CinemaMediaJobsRefresh: Decodable, Equatable {
    var error: String?
    var details: [CinemaMediaJobsRefreshDetail]

    enum CodingKeys: String, CodingKey { case error, details }
    init(error: String? = nil, details: [CinemaMediaJobsRefreshDetail] = []) {
        self.error = error
        self.details = details
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        error = try c.decodeIfPresent(String.self, forKey: .error)
        details = (try c.decodeIfPresent([CinemaMediaJobsRefreshDetail].self, forKey: .details)) ?? []
    }
}

/// 与原版 `cinema-job-status.js` 严格一致的入库状态核实逻辑：
/// 仅当本次 `refresh.details` 精确匹配到同一记录且无错误时，才展示「本次核到已入库」。
enum CinemaJobStatusFormatter {
    static func label(for job: CinemaMediaJob, refresh: CinemaMediaJobsRefresh?) -> (text: String, verifiedInLibrary: Bool) {
        switch job.status {
        case "queued": return ("已排队", false)
        case "searching": return ("查找中", false)
        case "waiting": return ("等待片源", false)
        case "checking": return ("核对中", false)
        case "cancelled": return ("已停止", false)
        case "submitted" where job.kind == "探索入库": return ("等待入库", false)
        case "in_library" where job.kind == "探索入库": return ("已入库", true)
        default: break
        }
        if job.status == "failed" {
            let parts = ["提交失败", job.message].compactMap { $0?.isEmpty == false ? $0 : nil }
            return (parts.joined(separator: " · "), false)
        }
        if job.status == "duplicate" { return ("来源返回重复 · 入库未核实", false) }
        if job.status == "submitted" { return ("已提交请求 · 入库未核实", false) }

        let hits: [CinemaMediaJobsRefreshDetail] = (job.id > 0 ? (refresh?.details.filter { $0.id == job.id } ?? []) : [])
        let hit = hits.count == 1 ? hits[0] : nil
        let checked: Bool = {
            guard let hit, let refresh else { return false }
            let noRefreshErr = (refresh.error ?? "").isEmpty
            let noHitErr = (hit.error ?? "").isEmpty
            return noRefreshErr && noHitErr
                && hit.verified != false
                && hit.skippedGeneric != true
                && hit.recognized != false
                && hit.title == job.title
                && hit.status == job.status
                && hit.tmdbId == job.tmdbId
        }()
        if job.status == "in_library" {
            return (checked ? "本次核到已入库" : "上次登记已入库 · 本次未核实", checked)
        }
        if job.status == "offline" {
            return (checked ? "本次核到尚未入库" : "上次登记未入库 · 本次未核实", false)
        }
        return (job.statusLabel ?? "状态未核实", false)
    }
}

struct CinemaOfflineTask: Decodable, Identifiable, Equatable {
    var name: String
    var status: String
    var percent: Double?
    var size: String?
    var addedJst: String?

    var id: String { "\(name)-\(addedJst ?? "")" }

    enum CodingKeys: String, CodingKey { case name, status, percent, size, addedJst }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = (try c.decodeIfPresent(String.self, forKey: .name)) ?? ""
        status = (try c.decodeIfPresent(String.self, forKey: .status)) ?? ""
        percent = try c.decodeIfPresent(Double.self, forKey: .percent)
        size = try c.decodeIfPresent(String.self, forKey: .size)
        addedJst = try c.decodeIfPresent(String.self, forKey: .addedJst)
    }
}

struct CinemaMediaJobsResponse: Decodable, Equatable {
    var ok: Bool
    var jobs: [CinemaMediaJob]
    var offlineTasks: [CinemaOfflineTask]
    var offlineError: String
    var refresh: CinemaMediaJobsRefresh?

    enum CodingKeys: String, CodingKey { case ok, jobs, offlineTasks, offlineError, refresh }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try c.decodeIfPresent(Bool.self, forKey: .ok)) ?? false
        jobs = (try c.decodeIfPresent([CinemaMediaJob].self, forKey: .jobs)) ?? []
        offlineTasks = (try c.decodeIfPresent([CinemaOfflineTask].self, forKey: .offlineTasks)) ?? []
        offlineError = (try c.decodeIfPresent(String.self, forKey: .offlineError)) ?? ""
        refresh = try c.decodeIfPresent(CinemaMediaJobsRefresh.self, forKey: .refresh)
    }
}

struct CinemaMediaActionReceipt: Decodable, Equatable {
    var ok: Bool?
    var state: String?
    var message: String?
    var hint: String?
    var error: String?
    var retryId: Int?
    var retry: String?
}

// MARK: - 问虹夏对话（/api/chat/threads）

struct ChatThreadSummary: Decodable, Identifiable, Equatable {
    var id: Int
    var title: String
    var pin: String?
    var archived: Bool

    enum CodingKeys: String, CodingKey { case id, title, pin, archived }
    init(id: Int, title: String = "", pin: String? = nil, archived: Bool = false) {
        self.id = id; self.title = title; self.pin = pin; self.archived = archived
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(Int.self, forKey: .id)
        title = (try c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        pin = try c.decodeIfPresent(String.self, forKey: .pin)
        archived = (try c.decodeIfPresent(Bool.self, forKey: .archived)) ?? false
    }
}

struct ChatThreadsResponse: Decodable, Equatable {
    var threads: [ChatThreadSummary]
    var pinned: [ChatThreadSummary]

    enum CodingKeys: String, CodingKey { case threads, pinned }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        threads = (try c.decodeIfPresent([ChatThreadSummary].self, forKey: .threads)) ?? []
        pinned = (try c.decodeIfPresent([ChatThreadSummary].self, forKey: .pinned)) ?? []
    }
}

struct ChatThreadDetailResponse: Decodable, Equatable {
    var thread: ChatThreadSummary
    var messages: [ChatMessage]

    enum CodingKeys: String, CodingKey { case thread, messages }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        thread = try c.decode(ChatThreadSummary.self, forKey: .thread)
        messages = (try c.decodeIfPresent([ChatMessage].self, forKey: .messages)) ?? []
    }
}

struct ChatPart: Decodable, Equatable {
    var type: String
    var text: String?
}

struct ChatMessage: Decodable, Identifiable, Equatable {
    var id: Int
    var role: String
    var speaker: String?
    var parts: [ChatPart]
    var status: String
    var error: String?
    var createdAt: String?

    var plainText: String {
        let joined = parts.compactMap { $0.type == "text" ? $0.text : nil }
            .joined(separator: "\n")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if !joined.isEmpty { return joined }
        if status == "failed", let error, !error.isEmpty { return error }
        return ""
    }

    enum CodingKeys: String, CodingKey { case id, role, speaker, parts, status, error, createdAt }
    init(id: Int, role: String, speaker: String? = nil, parts: [ChatPart] = [], status: String = "done", error: String? = nil, createdAt: String? = nil) {
        self.id = id; self.role = role; self.speaker = speaker; self.parts = parts
        self.status = status; self.error = error; self.createdAt = createdAt
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(Int.self, forKey: .id)
        role = (try c.decodeIfPresent(String.self, forKey: .role)) ?? "assistant"
        speaker = try c.decodeIfPresent(String.self, forKey: .speaker)
        parts = (try c.decodeIfPresent([ChatPart].self, forKey: .parts)) ?? []
        status = (try c.decodeIfPresent(String.self, forKey: .status)) ?? "done"
        error = try c.decodeIfPresent(String.self, forKey: .error)
        createdAt = try c.decodeIfPresent(String.self, forKey: .createdAt)
    }
}

struct ChatStartPayload: Decodable, Equatable {
    var thread: ChatThreadSummary
    var user: ChatMessage?
    var assistant: ChatMessage
}

struct ChatNijikaSnapshot: Decodable, Equatable {
    var messageId: Int
    var said: String
    var status: String
    var text: String

    enum CodingKeys: String, CodingKey { case messageId, said, status, text }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        messageId = (try c.decodeIfPresent(Int.self, forKey: .messageId)) ?? 0
        said = (try c.decodeIfPresent(String.self, forKey: .said)) ?? ""
        status = (try c.decodeIfPresent(String.self, forKey: .status)) ?? ""
        text = (try c.decodeIfPresent(String.self, forKey: .text)) ?? ""
    }
}

struct ChatDonePayload: Decodable, Equatable { var message: ChatMessage }
struct ChatErrorPayload: Decodable, Equatable { var message: ChatMessage?; var detail: String? }

enum ChatSSEFrame: Equatable {
    case start(seq: Int?, payload: ChatStartPayload)
    case nijika(seq: Int?, snapshot: ChatNijikaSnapshot)
    case done(seq: Int?, message: ChatMessage)
    case error(seq: Int?, message: ChatMessage?, detail: String?)
    case ignored
}

enum ChatSSEDecoder {
    static func decode(_ event: SSEEvent) throws -> ChatSSEFrame? {
        guard let data = event.data.data(using: .utf8) else { return nil }
        switch event.event {
        case "start":
            return .start(seq: event.id, payload: try CinemaJSON.decode(ChatStartPayload.self, from: data))
        case "nijika":
            return .nijika(seq: event.id, snapshot: try CinemaJSON.decode(ChatNijikaSnapshot.self, from: data))
        case "done":
            return .done(seq: event.id, message: try CinemaJSON.decode(ChatDonePayload.self, from: data).message)
        case "error":
            let err = try CinemaJSON.decode(ChatErrorPayload.self, from: data)
            return .error(seq: event.id, message: err.message, detail: err.detail ?? err.message?.error)
        default:
            return .ignored
        }
    }
}

/// 只有 Bangumi 使用无来源的星标。动画优先 Bangumi（并列豆瓣），不回退 IMDb；非动画优先 IMDb + 豆瓣。
enum CinemaScore {
    static func label(_ score: String?, rating: Double?, isAnime: Bool = false) -> String? {
        var fallback: String?
        var imdb: String?
        for part in (score ?? "").split(separator: "·") {
            let source = part.trimmingCharacters(in: .whitespacesAndNewlines)
            let fields = source.split(whereSeparator: \.isWhitespace)
            guard let first = fields.first else { continue }
            if first.lowercased().hasPrefix("tmdb") { continue }
            if first.lowercased() == "bangumi" {
                if fields.count == 2, let value = Double(fields[1]), value > 0, value <= 10 {
                    return "★ " + fields[1]
                }
            } else if first.lowercased() == "imdb", fields.count > 1,
                      let value = Double(fields[1].prefix(while: { $0.isNumber || $0 == "." })), value > 0, value <= 10 {
                if !isAnime {
                    imdb = source
                }
            } else if fallback == nil, source.contains(where: \.isNumber) {
                fallback = first.first?.isNumber == true ? "来源未知 " + source : source
            }
        }
        if let imdb { return imdb }
        if isAnime { return nil }
        if let fallback { return fallback }
        return nil
    }
}

extension CinemaCard {
    var displayScore: String? { CinemaScore.label(score, rating: rating, isAnime: isAnime) }
}

extension CinemaItemDetail {
    var displayScore: String? { CinemaScore.label(score, rating: rating, isAnime: isAnime) }
}
