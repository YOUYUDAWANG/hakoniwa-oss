import Foundation

enum PlaybackError: Error, CustomNSError {
    case itemFailed, seekFailed, offlineUnavailable

    static let errorDomain = "Yinqi.Playback"
    var errorCode: Int {
        switch self {
        case .itemFailed: -1
        case .seekFailed: -2
        case .offlineUnavailable: -3
        }
    }
}

struct Song: Codable, Identifiable, Equatable, Hashable, Sendable {
    let id: String
    let title: String
    let artist: String
    let album: String
    let duration: Double?
    let suffix: String?
    let bitRate: Int?
    let coverArt: String?
    var artistId: String?
    var albumId: String?
    var track: Int?
    var year: Int?
    var starred: Bool?
    var size: Int64?
    var playCount: Int?
    var created: String?
    var trackGain: Double?
    var trackPeak: Double?
    var albumGain: Double?
    var albumPeak: Double?
    var bpm: Double?
    var energy: Int?
    var calm: Int?
    var provider: String?
    var sourceLabel: String?
    var inLibrary: Bool?
    var libraryId: String?
    var sources: [String]?
    var releaseDate: String?
    var hot: Int?
    var plays: Int?
    var recBatch: String?
    var recSurface: String?
    var playSource: String?
    var reasonTag: String?
    var queuedBy: String?
    var onlineAlbumId: String?

    static let probeFormats = ["flac", "mp3", "opus", "ogg", "m4a"]

    enum CodingKeys: String, CodingKey {
        case id, title, artist, album, duration, suffix, bitRate, coverArt
        case artistId, albumId, track, year, starred, size, playCount, created
        case trackGain, trackPeak, albumGain, albumPeak, bpm, energy, calm
        case provider, sourceLabel, inLibrary, libraryId, sources, releaseDate
        case hot, plays, recBatch, recSurface, playSource, reasonTag, queuedBy, onlineAlbumId
    }

    private enum FallbackCodingKeys: String, CodingKey {
        case rec_batch, rec_surface, play_source, reason_tag, queued_by, by, online_album_id
    }

    init(
        id: String, title: String, artist: String, album: String,
        duration: Double? = nil, suffix: String? = nil, bitRate: Int? = nil, coverArt: String? = nil,
        artistId: String? = nil, albumId: String? = nil, track: Int? = nil, year: Int? = nil,
        starred: Bool? = nil, size: Int64? = nil, playCount: Int? = nil, created: String? = nil,
        trackGain: Double? = nil, trackPeak: Double? = nil,
        albumGain: Double? = nil, albumPeak: Double? = nil,
        bpm: Double? = nil, energy: Int? = nil, calm: Int? = nil,
        provider: String? = nil, sourceLabel: String? = nil, inLibrary: Bool? = nil,
        libraryId: String? = nil, sources: [String]? = nil, releaseDate: String? = nil,
        hot: Int? = nil, plays: Int? = nil, recBatch: String? = nil,
        recSurface: String? = nil, playSource: String? = nil, reasonTag: String? = nil,
        queuedBy: String? = nil, onlineAlbumId: String? = nil
    ) {
        self.id = id
        self.title = title
        self.artist = artist
        self.album = album
        self.duration = duration
        self.suffix = suffix
        self.bitRate = bitRate
        self.coverArt = coverArt
        self.artistId = artistId
        self.albumId = albumId
        self.track = track
        self.year = year
        self.starred = starred
        self.size = size
        self.playCount = playCount
        self.created = created
        self.trackGain = trackGain
        self.trackPeak = trackPeak
        self.albumGain = albumGain
        self.albumPeak = albumPeak
        self.bpm = bpm
        self.energy = energy
        self.calm = calm
        self.provider = provider
        self.sourceLabel = sourceLabel
        self.inLibrary = inLibrary
        self.libraryId = libraryId
        self.sources = sources
        self.releaseDate = releaseDate
        self.hot = hot
        self.plays = plays
        self.recBatch = recBatch
        self.recSurface = recSurface
        self.playSource = playSource
        self.reasonTag = reasonTag
        self.queuedBy = queuedBy
        self.onlineAlbumId = onlineAlbumId
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try c.decode(String.self, forKey: .id)
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? "未知曲目"
        self.artist = (try? c.decodeIfPresent(String.self, forKey: .artist)) ?? ""
        self.album = (try? c.decodeIfPresent(String.self, forKey: .album)) ?? ""
        self.duration = try? c.decodeIfPresent(Double.self, forKey: .duration)
        self.suffix = try? c.decodeIfPresent(String.self, forKey: .suffix)
        self.bitRate = try? c.decodeIfPresent(Int.self, forKey: .bitRate)
        self.coverArt = try? c.decodeIfPresent(String.self, forKey: .coverArt)
        self.artistId = try? c.decodeIfPresent(String.self, forKey: .artistId)
        self.albumId = try? c.decodeIfPresent(String.self, forKey: .albumId)
        self.track = try? c.decodeIfPresent(Int.self, forKey: .track)
        self.year = try? c.decodeIfPresent(Int.self, forKey: .year)
        self.starred = try? c.decodeIfPresent(Bool.self, forKey: .starred)
        self.size = try? c.decodeIfPresent(Int64.self, forKey: .size)
        self.playCount = try? c.decodeIfPresent(Int.self, forKey: .playCount)
        self.created = try? c.decodeIfPresent(String.self, forKey: .created)
        self.trackGain = try? c.decodeIfPresent(Double.self, forKey: .trackGain)
        self.trackPeak = try? c.decodeIfPresent(Double.self, forKey: .trackPeak)
        self.albumGain = try? c.decodeIfPresent(Double.self, forKey: .albumGain)
        self.albumPeak = try? c.decodeIfPresent(Double.self, forKey: .albumPeak)
        self.bpm = try? c.decodeIfPresent(Double.self, forKey: .bpm)
        self.energy = try? c.decodeIfPresent(Int.self, forKey: .energy)
        self.calm = try? c.decodeIfPresent(Int.self, forKey: .calm)
        self.provider = try? c.decodeIfPresent(String.self, forKey: .provider)
        self.sourceLabel = try? c.decodeIfPresent(String.self, forKey: .sourceLabel)
        self.inLibrary = try? c.decodeIfPresent(Bool.self, forKey: .inLibrary)
        self.libraryId = try? c.decodeIfPresent(String.self, forKey: .libraryId)
        self.sources = try? c.decodeIfPresent([String].self, forKey: .sources)
        self.releaseDate = try? c.decodeIfPresent(String.self, forKey: .releaseDate)
        self.hot = try? c.decodeIfPresent(Int.self, forKey: .hot)
        self.plays = try? c.decodeIfPresent(Int.self, forKey: .plays)
        let fb = try? decoder.container(keyedBy: FallbackCodingKeys.self)
        self.recBatch = (try? c.decodeIfPresent(String.self, forKey: .recBatch))
            ?? (try? fb?.decodeIfPresent(String.self, forKey: .rec_batch))
        self.recSurface = (try? c.decodeIfPresent(String.self, forKey: .recSurface))
            ?? (try? fb?.decodeIfPresent(String.self, forKey: .rec_surface))
        self.playSource = (try? c.decodeIfPresent(String.self, forKey: .playSource))
            ?? (try? fb?.decodeIfPresent(String.self, forKey: .play_source))
        self.reasonTag = (try? c.decodeIfPresent(String.self, forKey: .reasonTag))
            ?? (try? fb?.decodeIfPresent(String.self, forKey: .reason_tag))
        self.queuedBy = (try? c.decodeIfPresent(String.self, forKey: .queuedBy))
            ?? (try? fb?.decodeIfPresent(String.self, forKey: .queued_by))
            ?? (try? fb?.decodeIfPresent(String.self, forKey: .by))
        self.onlineAlbumId = (try? c.decodeIfPresent(String.self, forKey: .onlineAlbumId))
            ?? (try? fb?.decodeIfPresent(String.self, forKey: .online_album_id))
    }

    var effectivePlaySource: String {
        if let src = playSource?.trimmingCharacters(in: .whitespacesAndNewlines), !src.isEmpty {
            return src == "pick" ? "nijika" : src
        }
        if let surf = recSurface?.trimmingCharacters(in: .whitespacesAndNewlines), !surf.isEmpty {
            return surf == "pick" ? "nijika" : surf
        }
        return ""
    }

    var effectiveQueuedBy: String {
        queuedBy == "nijika" ? "nijika" : "user"
    }

    func withPlaySource(_ source: String?, queuedBy: String? = nil) -> Song {
        var copy = self
        if let source = source?.trimmingCharacters(in: .whitespacesAndNewlines), !source.isEmpty {
            let hasServerSurface = !(copy.recSurface?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ?? true)
            let hasExistingSource = !(copy.playSource?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ?? true)
            if !hasServerSurface && !hasExistingSource {
                copy.playSource = String(source.prefix(64))
            }
        }
        if let queuedBy = queuedBy?.trimmingCharacters(in: .whitespacesAndNewlines), !queuedBy.isEmpty {
            copy.queuedBy = queuedBy == "nijika" ? "nijika" : "user"
        }
        return copy
    }

    func hydrated(with librarySong: Song) -> Song {
        guard librarySong.id == id else { return self }
        return Song(
            id: id,
            title: title.isEmpty ? librarySong.title : title,
            artist: artist.isEmpty ? librarySong.artist : artist,
            album: album.isEmpty ? librarySong.album : album,
            duration: duration ?? librarySong.duration,
            suffix: (suffix?.isEmpty == false) ? suffix : librarySong.suffix,
            bitRate: bitRate ?? librarySong.bitRate,
            coverArt: (coverArt?.isEmpty == false) ? coverArt : librarySong.coverArt,
            artistId: (artistId?.isEmpty == false) ? artistId : librarySong.artistId,
            albumId: (albumId?.isEmpty == false) ? albumId : librarySong.albumId,
            track: track ?? librarySong.track,
            year: year ?? librarySong.year,
            starred: starred ?? librarySong.starred,
            size: size ?? librarySong.size,
            playCount: playCount ?? librarySong.playCount,
            created: created ?? librarySong.created,
            trackGain: trackGain ?? librarySong.trackGain,
            trackPeak: trackPeak ?? librarySong.trackPeak,
            albumGain: albumGain ?? librarySong.albumGain,
            albumPeak: albumPeak ?? librarySong.albumPeak,
            bpm: bpm ?? librarySong.bpm,
            energy: energy ?? librarySong.energy,
            calm: calm ?? librarySong.calm,
            provider: provider ?? librarySong.provider,
            sourceLabel: sourceLabel ?? librarySong.sourceLabel,
            inLibrary: inLibrary ?? librarySong.inLibrary,
            libraryId: libraryId ?? librarySong.libraryId,
            sources: sources ?? librarySong.sources,
            releaseDate: releaseDate ?? librarySong.releaseDate,
            hot: hot ?? librarySong.hot,
            plays: plays ?? librarySong.plays,
            recBatch: recBatch,
            recSurface: recSurface,
            playSource: playSource,
            reasonTag: reasonTag,
            queuedBy: queuedBy,
            onlineAlbumId: onlineAlbumId ?? librarySong.onlineAlbumId
        )
    }

    var format: String { suffix?.lowercased() ?? "" }
    var knownDuration: Double { duration.flatMap { $0.isFinite && $0 > 0 ? $0 : nil } ?? 0 }
    var isStarred: Bool { starred == true }
    var isOnline: Bool { id.hasPrefix("online:") }
    var isAlreadyInLibrary: Bool { !isOnline || inLibrary == true || (libraryId?.isEmpty == false) }
    var displaySourceLabel: String? {
        if let sourceLabel, !sourceLabel.isEmpty { return sourceLabel }
        switch provider?.lowercased() {
        case "netease": return "网易云"
        case "qq": return "QQ"
        case "kuwo": return "酷我"
        case "youtube": return "YouTube"
        default: return nil
        }
    }
    var resolvedCoverID: String? {
        if let coverArt, !coverArt.isEmpty { return coverArt }
        if isOnline { return id }
        if let albumId, !albumId.isEmpty { return "al-\(albumId)" }
        return id.isEmpty ? nil : "mf-\(id)"
    }
}

struct Album: Codable, Identifiable, Equatable, Hashable, Sendable {
    let id: String
    let name: String
    let artist: String
    let artistId: String?
    let year: Int?
    let songCount: Int?
    let duration: Double?
    let coverArt: String?
    var starred: Bool?
    var playCount: Int?
    var played: String?
    var created: String?

    var resolvedCoverID: String? {
        if let coverArt, !coverArt.isEmpty { return coverArt }
        return "al-\(id)"
    }
}

struct Artist: Codable, Identifiable, Equatable, Hashable, Sendable {
    let id: String
    let name: String
    let albumCount: Int?
    let coverArt: String?
    var starred: Bool?

    var resolvedCoverID: String? {
        if let coverArt, !coverArt.isEmpty { return coverArt }
        return "ar-\(id)"
    }
}

struct Playlist: Codable, Identifiable, Equatable, Hashable, Sendable {
    let id: String
    let name: String
    let songCount: Int?
    let duration: Double?
    let coverArt: String?
    let comment: String?
    var songIds: [String]?
}

struct SongPage: Decodable {
    let songs: [Song]
    let next: Int?
    let total: Int?
}

struct CatalogSnapshot: Decodable, Sendable {
    let version: String
    let songs: [Song]
    let albums: [Album]
    let artists: [Artist]
    let playlists: [Playlist]
}

struct RadioStyleOption: Codable, Identifiable, Equatable, Sendable {
    let id: String
    let label: String
    let hint: String?
}

struct RadioStation: Codable, Identifiable, Equatable, Sendable {
    let id: String
    let title: String
    let kind: String?
    let tag: String?
    let style: String?
    let covers: [String]?
}

struct RadioStationsResponse: Decodable, Sendable {
    let configured: Bool
    let style: String
    let styles: [RadioStyleOption]
    let stations: [RadioStation]
}

struct RadioBatchResponse: Decodable, Sendable {
    let songs: [Song]
    let station: RadioStation?
    let stationID: String?
    let style: String?
    let promptSpecJSON: Data?

    enum CodingKeys: String, CodingKey {
        case songs, station, style
        case promptSpec = "prompt_spec"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.songs = (try? c.decodeIfPresent([Song].self, forKey: .songs)) ?? []
        self.style = try? c.decodeIfPresent(String.self, forKey: .style)
        if let obj = try? c.decodeIfPresent(RadioStation.self, forKey: .station) {
            self.station = obj
            self.stationID = obj.id
        } else if let rawID = try? c.decodeIfPresent(String.self, forKey: .station) {
            self.station = nil
            self.stationID = rawID
        } else {
            self.station = nil
            self.stationID = nil
        }
        if let rawSpec = try? c.decodeIfPresent(AnyCodableJSON.self, forKey: .promptSpec),
           let data = try? JSONEncoder().encode(rawSpec) {
            self.promptSpecJSON = data
        } else {
            self.promptSpecJSON = nil
        }
    }
}

/// Lightweight Sendable JSON value wrapper so opaque server specs (`prompt_spec`) round-trip untouched.
private enum AnyCodableJSON: Codable, Sendable {
    case null
    case bool(Bool)
    case int(Int)
    case double(Double)
    case string(String)
    case array([AnyCodableJSON])
    case object([String: AnyCodableJSON])

    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if c.decodeNil() { self = .null }
        else if let v = try? c.decode(Bool.self) { self = .bool(v) }
        else if let v = try? c.decode(Int.self) { self = .int(v) }
        else if let v = try? c.decode(Double.self) { self = .double(v) }
        else if let v = try? c.decode(String.self) { self = .string(v) }
        else if let v = try? c.decode([AnyCodableJSON].self) { self = .array(v) }
        else if let v = try? c.decode([String: AnyCodableJSON].self) { self = .object(v) }
        else { self = .null }
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .null: try c.encodeNil()
        case .bool(let v): try c.encode(v)
        case .int(let v): try c.encode(v)
        case .double(let v): try c.encode(v)
        case .string(let v): try c.encode(v)
        case .array(let v): try c.encode(v)
        case .object(let v): try c.encode(v)
        }
    }
}

struct DailyPick: Codable, Sendable {
    let date: String?
    let title: String?
    let note: String?
    let songs: [Song]?

    init(date: String? = nil, title: String? = nil, note: String? = nil, songs: [Song]? = nil) {
        self.date = date
        self.title = title
        self.note = note
        self.songs = songs
    }

    enum CodingKeys: String, CodingKey {
        case date, day, title, note, line, songs
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.date = (try? c.decodeIfPresent(String.self, forKey: .day))
            ?? (try? c.decodeIfPresent(String.self, forKey: .date))
        self.title = try? c.decodeIfPresent(String.self, forKey: .title)
        self.note = (try? c.decodeIfPresent(String.self, forKey: .line))
            ?? (try? c.decodeIfPresent(String.self, forKey: .note))
        self.songs = try? c.decodeIfPresent([Song].self, forKey: .songs)
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encodeIfPresent(date, forKey: .date)
        try c.encodeIfPresent(title, forKey: .title)
        try c.encodeIfPresent(note, forKey: .note)
        try c.encodeIfPresent(songs, forKey: .songs)
    }
}

struct ForYouFreshBucket: Codable, Sendable {
    let songs: [Song]
}

struct ForYouResponse: Decodable, Sendable {
    let day: String?
    let daily: DailyPick?
    let fresh: ForYouFreshBucket?
    let style: String?
}

struct DailyPickRefreshResponse: Decodable, Sendable {
    let daily: DailyPick?
    let reason: String?
}

struct AlbumDetailResponse: Decodable, Sendable {
    let album: Album
    let songs: [Song]
}

struct ArtistDetailResponse: Decodable, Sendable {
    let artist: Artist
    let albums: [Album]
}

struct PlaylistWaitingItem: Decodable, Identifiable, Equatable, Sendable {
    let id: Int
    let title: String
    let artist: String
    let status: String
    let message: String?
    let since: String?

    var isFailed: Bool { status.lowercased() == "failed" }

    var displayMessage: String {
        if isFailed {
            let detail = message?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            return detail.isEmpty ? "入库没有完成" : "入库没有完成：\(detail)"
        }
        let detail = message?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return detail.isEmpty ? "正在入库，完成后自动加入" : detail
    }
}

struct PlaylistDetailResponse: Decodable, Sendable {
    let playlist: Playlist
    let songs: [Song]
    let waiting: [PlaylistWaitingItem]

    enum CodingKeys: String, CodingKey {
        case playlist, songs, waiting
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.playlist = try c.decode(Playlist.self, forKey: .playlist)
        self.songs = (try? c.decodeIfPresent([Song].self, forKey: .songs)) ?? []
        self.waiting = (try? c.decodeIfPresent([PlaylistWaitingItem].self, forKey: .waiting)) ?? []
    }
}

struct MusicSearchResponse: Decodable, Sendable {
    let artists: [Artist]
    let albums: [Album]
    let songs: [Song]
}

struct HandoffPayload: Codable, Equatable, Sendable {
    let device: String
    let song: Song?
    let queue: [Song]
    let queueIndex: Int
    let position: Double
    let duration: Double
    let status: String
    let `repeat`: String
    let updatedAt: String?

    enum CodingKeys: String, CodingKey {
        case device, song, queue, position, duration, status, `repeat`
        case queueIndex = "queue_index"
        case updatedAt = "updated_at"
    }

    static func parseISO8601(_ raw: String?) -> Date? {
        guard let raw, !raw.isEmpty else { return nil }
        let withFrac = ISO8601DateFormatter()
        withFrac.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = withFrac.date(from: raw) { return d }
        let plain = ISO8601DateFormatter()
        plain.formatOptions = [.withInternetDateTime]
        return plain.date(from: raw)
    }

    func isStale(now: Date = Date(), maxAge: TimeInterval = 86_400) -> Bool {
        guard let updated = Self.parseISO8601(updatedAt) else { return false }
        return now.timeIntervalSince(updated) > maxAge
    }

    /// Compensates for elapsed wall-clock time while the source device was actively playing.
    func effectivePosition(now: Date = Date()) -> Double {
        let base = max(0, position.isFinite ? position : 0)
        guard status == "playing", let updated = Self.parseISO8601(updatedAt) else {
            return duration > 0 ? min(base, duration) : base
        }
        let elapsed = now.timeIntervalSince(updated)
        guard elapsed > 0 && elapsed < 600 else {
            return duration > 0 ? min(base, duration) : base
        }
        let projected = base + elapsed
        return duration > 0 ? min(projected, max(0, duration - 0.5)) : projected
    }

    var resolvedTitle: String {
        let t = song?.title.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return t.isEmpty ? "正在播放" : t
    }

    var resolvedArtist: String {
        song?.artist ?? ""
    }

    var resolvedSongID: String {
        song?.id ?? ""
    }

    var deviceLabel: String {
        let lower = device.lowercased()
        if lower.contains("web") || lower.contains("browser") || lower == "desktop" { return "网页" }
        if lower.contains("iphone") || lower.contains("ios") { return "iPhone" }
        if lower.contains("ipad") { return "iPad" }
        if lower.contains("mac") || lower.contains("desktop") { return "Mac" }
        return device.isEmpty ? "另一台设备" : device
    }

    var deviceIcon: String {
        let lower = device.lowercased()
        if lower.contains("web") || lower.contains("browser") || lower == "desktop" { return "globe" }
        if lower.contains("iphone") || lower.contains("ios") { return "iphone" }
        if lower.contains("ipad") { return "ipad" }
        if lower.contains("mac") || lower.contains("desktop") { return "laptopcomputer" }
        return "hifispeaker.2"
    }
}

struct HandoffEnvelope: Decodable, Sendable {
    let handoff: HandoffPayload?
}

struct MusicSessionCommand: Decodable, Equatable, Sendable {
    let id: Int
    let action: String
    let expectedRevision: Int?
    let position: Double?
    let volume: Double?
    let songs: [Song]
    let next: Bool?

    private enum CodingKeys: String, CodingKey {
        case id, action, args
        case expectedRevision = "expected_revision"
    }

    private enum ArgsKeys: String, CodingKey {
        case position, volume, songs, song, next
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try c.decode(Int.self, forKey: .id)
        self.action = try c.decode(String.self, forKey: .action)
        self.expectedRevision = try? c.decodeIfPresent(Int.self, forKey: .expectedRevision)
        if let args = try? c.nestedContainer(keyedBy: ArgsKeys.self, forKey: .args) {
            self.position = try? args.decodeIfPresent(Double.self, forKey: .position)
            self.volume = try? args.decodeIfPresent(Double.self, forKey: .volume)
            self.next = try? args.decodeIfPresent(Bool.self, forKey: .next)
            if let list = try? args.decodeIfPresent([Song].self, forKey: .songs), !list.isEmpty {
                self.songs = list
            } else if let single = try? args.decodeIfPresent(Song.self, forKey: .song) {
                self.songs = [single]
            } else {
                self.songs = []
            }
        } else {
            self.position = nil
            self.volume = nil
            self.next = nil
            self.songs = []
        }
    }
}

struct MusicSessionHeartbeatResponse: Decodable, Sendable {
    let commands: [MusicSessionCommand]

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.commands = (try? c.decodeIfPresent([MusicSessionCommand].self, forKey: .commands)) ?? []
    }

    private enum CodingKeys: String, CodingKey { case commands }
}

struct AvoidSongItem: Codable, Identifiable, Equatable, Sendable {
    let songId: String
    let title: String
    let artist: String
    let createdAt: String?

    var id: String { songId }

    private enum CodingKeys: String, CodingKey {
        case songId = "song_id"
        case id
        case title, artist
        case createdAt = "created_at"
    }

    init(songId: String, title: String, artist: String, createdAt: String? = nil) {
        self.songId = songId
        self.title = title
        self.artist = artist
        self.createdAt = createdAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.songId = (try? c.decode(String.self, forKey: .songId))
            ?? (try? c.decode(String.self, forKey: .id))
            ?? ""
        self.title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? "未知曲目"
        self.artist = (try? c.decodeIfPresent(String.self, forKey: .artist)) ?? ""
        self.createdAt = try? c.decodeIfPresent(String.self, forKey: .createdAt)
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(songId, forKey: .songId)
        try c.encode(title, forKey: .title)
        try c.encode(artist, forKey: .artist)
        try c.encodeIfPresent(createdAt, forKey: .createdAt)
    }
}

struct AvoidListResponse: Decodable, Sendable {
    let songs: [AvoidSongItem]
}

enum NetworkKind: String, Codable, Equatable, Sendable {
    case unknown, offline, wifi, cellular, expensive, wired, other

    static func classify(connected: Bool, cellular: Bool, wifi: Bool, expensive: Bool, wired: Bool) -> Self {
        if !connected { return .offline }
        if cellular { return .cellular }
        if expensive { return .expensive }
        if wifi { return .wifi }
        if wired { return .wired }
        return .other
    }

    var isOnline: Bool { self != .offline }
    var isUnmetered: Bool { self == .wifi || self == .wired }

    var profile: StreamProfile {
        switch self {
        case .cellular, .expensive: .saver
        default: .ios
        }
    }

    var label: String {
        switch self {
        case .unknown: "正在识别网络"
        case .offline: "离线"
        case .wifi: "Wi-Fi"
        case .cellular: "移动网络"
        case .expensive: "计费网络"
        case .wired: "有线网络"
        case .other: "其他网络"
        }
    }
}

enum StreamProfile: String, Codable, Sendable {
    case ios
    case saver = "ios-saver"
}

enum StreamVariant: String, Codable, Sendable, CaseIterable {
    case original, apple, saver

    var label: String {
        switch self {
        case .original: "原版"
        case .apple: "苹果版"
        case .saver: "省流版"
        }
    }

    var isFullQuality: Bool { self != .saver }
}

enum StreamSource: String, Codable, Sendable {
    case direct, hakoniwa, local
}

enum RepeatMode: String, Codable, Equatable, Sendable {
    case off, all, one

    var next: Self {
        switch self {
        case .off: .all
        case .all: .one
        case .one: .off
        }
    }

    var icon: String {
        switch self {
        case .off, .all: "repeat"
        case .one: "repeat.1"
        }
    }

    var label: String {
        switch self {
        case .off: "列表顺序"
        case .all: "列表循环"
        case .one: "单曲循环"
        }
    }
}

enum AudioCacheTier: String, Codable, Equatable, Sendable {
    case pinned
    case auto
}

struct CachedAudioRecord: Codable, Equatable, Sendable {
    let songID: String
    let fileSize: Int64
    let variant: StreamVariant
    var tier: AudioCacheTier
    let fileName: String
    let bytes: Int64
    var accessedAt: Date
    let createdAt: Date
}

struct StorageSummary: Equatable, Sendable {
    let pinnedBytes: Int64
    let pinnedCount: Int
    let autoBytes: Int64
    let autoCount: Int
    var totalBytes: Int64 { pinnedBytes + autoBytes }
    var totalCount: Int { pinnedCount + autoCount }
}

struct ScrobbleOutboxItem: Codable, Identifiable, Equatable, Sendable {
    let id: String
    let song: Song
    let duration: Double
    let listened: Double
    let position: Double
    let reason: String
    let resumed: Bool
    let startedMS: Double
    let endedMS: Double?
    let shouldScrobbleLibrary: Bool
    var playRecorded: Bool
    let queuedBy: String
    let startedBy: String
    let playSource: String?
    let recBatch: String?

    init(
        id: String,
        song: Song,
        duration: Double,
        listened: Double,
        position: Double,
        reason: String,
        resumed: Bool,
        startedMS: Double,
        endedMS: Double? = nil,
        shouldScrobbleLibrary: Bool,
        playRecorded: Bool = false,
        queuedBy: String = "user",
        startedBy: String = "user",
        playSource: String? = nil,
        recBatch: String? = nil
    ) {
        self.id = id
        self.song = song
        self.duration = duration
        self.listened = listened
        self.position = position
        self.reason = reason
        self.resumed = resumed
        self.startedMS = startedMS
        self.endedMS = endedMS
        self.shouldScrobbleLibrary = shouldScrobbleLibrary
        self.playRecorded = playRecorded
        self.queuedBy = queuedBy
        self.startedBy = startedBy
        self.playSource = playSource
        self.recBatch = recBatch
    }

    enum CodingKeys: String, CodingKey {
        case id, song, duration, listened, position, reason, resumed, startedMS, endedMS
        case shouldScrobbleLibrary, playRecorded, queuedBy, startedBy, playSource, recBatch
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try c.decode(String.self, forKey: .id)
        self.song = try c.decode(Song.self, forKey: .song)
        self.duration = try c.decode(Double.self, forKey: .duration)
        self.listened = try c.decode(Double.self, forKey: .listened)
        self.position = try c.decode(Double.self, forKey: .position)
        self.reason = try c.decode(String.self, forKey: .reason)
        self.resumed = try c.decode(Bool.self, forKey: .resumed)
        self.startedMS = try c.decode(Double.self, forKey: .startedMS)
        self.endedMS = try? c.decodeIfPresent(Double.self, forKey: .endedMS)
        self.shouldScrobbleLibrary = try c.decode(Bool.self, forKey: .shouldScrobbleLibrary)
        self.playRecorded = (try? c.decodeIfPresent(Bool.self, forKey: .playRecorded)) ?? false
        self.queuedBy = (try? c.decodeIfPresent(String.self, forKey: .queuedBy)) ?? "user"
        self.startedBy = (try? c.decodeIfPresent(String.self, forKey: .startedBy)) ?? "user"
        self.playSource = try? c.decodeIfPresent(String.self, forKey: .playSource)
        self.recBatch = try? c.decodeIfPresent(String.self, forKey: .recBatch)
    }
}

struct QueueSnapshot: Codable, Equatable, Sendable {
    let songs: [Song]
    let index: Int
    var position: Double
    var repeatMode: RepeatMode?
    var shuffleEnabled: Bool?
    var unshuffledSongs: [Song]?
    var radioStationID: String?
    var radioTitle: String?

    static let empty = Self(songs: [], index: 0, position: 0)
    var current: Song? { song(at: index) }
    var next: Song? { current == nil ? nil : song(at: index + 1) }
    var previous: Song? { current == nil ? nil : song(at: index - 1) }

    init(
        songs: [Song],
        index: Int,
        position: Double = 0,
        repeatMode: RepeatMode? = nil,
        shuffleEnabled: Bool? = nil,
        unshuffledSongs: [Song]? = nil,
        radioStationID: String? = nil,
        radioTitle: String? = nil
    ) {
        self.songs = songs
        self.index = songs.isEmpty ? 0 : min(max(index, 0), songs.count - 1)
        self.position = songs.isEmpty || !position.isFinite ? 0 : max(0, position)
        self.repeatMode = repeatMode
        self.shuffleEnabled = shuffleEnabled
        self.unshuffledSongs = unshuffledSongs
        self.radioStationID = radioStationID
        self.radioTitle = radioTitle
    }

    func moving(to index: Int) -> Self? {
        guard song(at: index) != nil else { return nil }
        return Self(
            songs: songs,
            index: index,
            position: 0,
            repeatMode: repeatMode,
            shuffleEnabled: shuffleEnabled,
            unshuffledSongs: unshuffledSongs,
            radioStationID: radioStationID,
            radioTitle: radioTitle
        )
    }

    static func restore(from data: Data?) -> Self {
        guard let data, let saved = try? JSONDecoder().decode(Self.self, from: data) else { return .empty }
        return Self(
            songs: saved.songs,
            index: saved.index,
            position: saved.position,
            repeatMode: saved.repeatMode,
            shuffleEnabled: saved.shuffleEnabled,
            unshuffledSongs: saved.unshuffledSongs,
            radioStationID: saved.radioStationID,
            radioTitle: saved.radioTitle
        )
    }

    private func song(at index: Int) -> Song? {
        songs.indices.contains(index) ? songs[index] : nil
    }
}

struct PlaybackStorage {
    private let defaults: UserDefaults
    private let key = "playback.queue"
    private let posKey = "playback.position"
    private let posSongKey = "playback.position.song_id"

    init(defaults: UserDefaults = .standard) { self.defaults = defaults }

    func load() -> QueueSnapshot {
        var snap = QueueSnapshot.restore(from: defaults.data(forKey: key))
        if let cur = snap.current,
           defaults.string(forKey: posSongKey) == cur.id,
           defaults.object(forKey: posKey) != nil {
            let savedPos = defaults.double(forKey: posKey)
            if savedPos.isFinite && savedPos >= 0 {
                snap.position = savedPos
            }
        }
        return snap
    }

    func save(_ snapshot: QueueSnapshot) {
        if let data = try? JSONEncoder().encode(snapshot) {
            defaults.set(data, forKey: key)
        }
        savePosition(snapshot.position, songID: snapshot.current?.id)
    }

    func savePosition(_ position: Double, songID: String?) {
        guard let songID, !songID.isEmpty, position.isFinite, position >= 0 else { return }
        defaults.set(position, forKey: posKey)
        defaults.set(songID, forKey: posSongKey)
    }
}
