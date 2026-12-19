import Foundation

extension MusicHTTP {
    // MARK: - Song Art Images, Queue & Batch Draw

    func fetchSongArtImages(
        songID: String,
        albumID: String? = nil,
        orientation: String? = nil,
        includeArchived: Bool = false,
        token: String
    ) async throws -> SongArtImagesResponse {
        var query: [String: String] = [:]
        if let albumID, !albumID.isEmpty { query["album_id"] = albumID }
        if let orientation, !orientation.isEmpty { query["orientation"] = orientation }
        if includeArchived { query["include_archived"] = "1" }
        return try await get("song-art/\(songID)/images", query: query, token: token)
    }

    /// 将角色数组规范化为后端 `normalize_idea_cast` 要求的 `{team: [name, ...]}` 字典（1~3 位去重角色；空则 nil）。
    static func groupedIdeaCast(from roles: [SongArtLineupRole]) -> [String: [String]]? {
        var grouped: [String: [String]] = [:]
        var total = 0
        for role in roles {
            guard total < 3 else { break }
            let team = role.team.trimmingCharacters(in: .whitespacesAndNewlines)
            let name = role.name.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !team.isEmpty, !name.isEmpty else { continue }
            var list = grouped[team] ?? []
            guard !list.contains(name) else { continue }
            list.append(name)
            grouped[team] = list
            total += 1
        }
        return grouped.isEmpty ? nil : grouped
    }

    static func makeSongArtBatchPayload(
        song: Song,
        subjects: [String],
        styles: [String],
        stylePool: [String]? = nil,
        outfit: String? = nil,
        count: Int,
        mode: SongArtBatchMode = .diff,
        note: String = "",
        chips: [String] = [],
        size: String = SongArtAspectPreset.mobileFull.sizeParam,
        ideaCast: [String: [String]]? = nil,
        intent: [String: Any]? = nil,
        lookSnapshot: [String: Any]? = nil,
        clientToken: String? = nil
    ) -> [String: Any] {
        var payload: [String: Any] = [
            "song_id": song.id,
            "title": song.title,
            "artist": song.artist,
            "album": song.album,
            "album_id": song.albumId ?? "",
            "cover_id": song.resolvedCoverID ?? "",
            "count": max(1, min(9, count)),
            "mode": mode.rawValue,
            "size": size
        ]
        if !subjects.isEmpty { payload["subjects"] = subjects }
        if !styles.isEmpty { payload["styles"] = styles }
        if let stylePool, !stylePool.isEmpty { payload["style_pool"] = stylePool }
        if let outfit, !outfit.isEmpty { payload["outfit"] = outfit }
        let trimmedNote = note.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedNote.isEmpty { payload["note"] = trimmedNote }
        if !chips.isEmpty { payload["chips"] = chips }
        if let ideaCast, !ideaCast.isEmpty { payload["idea_cast"] = ideaCast }
        if let intent, !intent.isEmpty { payload["intent"] = intent }
        if let lookSnapshot, !lookSnapshot.isEmpty { payload["look_snapshot"] = lookSnapshot }
        if let clientToken, !clientToken.isEmpty { payload["client_token"] = clientToken }
        return payload
    }

    func submitSongArtBatch(
        song: Song,
        subjects: [String],
        styles: [String],
        stylePool: [String]? = nil,
        outfit: String? = nil,
        count: Int,
        mode: SongArtBatchMode = .diff,
        note: String = "",
        chips: [String] = [],
        size: String = SongArtAspectPreset.mobileFull.sizeParam,
        ideaCast: [String: [String]]? = nil,
        intent: [String: Any]? = nil,
        lookSnapshot: [String: Any]? = nil,
        clientToken: String? = nil,
        token: String
    ) async throws -> SongArtDrawResponse {
        let payload = Self.makeSongArtBatchPayload(
            song: song, subjects: subjects, styles: styles, stylePool: stylePool, outfit: outfit, count: count,
            mode: mode, note: note, chips: chips, size: size,
            ideaCast: ideaCast, intent: intent, lookSnapshot: lookSnapshot, clientToken: clientToken
        )
        return try await post("song-art/batch", json: payload, token: token, timeout: 35)
    }

    func cancelSongArtQueue(itemID: String, token: String) async throws -> SongArtCancelQueueResponse {
        try await post("song-art/queue/cancel", json: ["id": itemID], token: token)
    }

    func setSongArtCoverWithOrientation(
        songID: String,
        imageID: Int?,
        orientation: String = "portrait",
        song: Song? = nil,
        token: String
    ) async throws {
        var payload: [String: Any] = ["orientation": orientation, "image_id": imageID ?? NSNull()]
        if let song {
            payload["title"] = song.title
            payload["artist"] = song.artist
            payload["album"] = song.album
            payload["album_id"] = song.albumId ?? ""
        }
        try await postVoid("song-art/\(songID)/cover", json: payload, token: token)
    }

    // MARK: - Multi-Scene Musical Stories (Zero Dialogue Bubble Hardcoded)

    /// 构造连续故事请求体：硬编码 `dialogue_mode = "none"`（用户拍板铁律 #2，彻底禁用对白气泡）。
    static func makeStoryCreatePayload(
        song: Song,
        orientation: String = "portrait",
        narrativeMode: SongArtNarrativeMode = .auto,
        styleKey: String = "",
        stylePool: [String]? = nil,
        subject: String = "",
        cast: [String: [String]?]? = nil,
        outfit: String? = nil,
        sceneCount: Int? = nil,
        durationMs: Int? = nil,
        note: String = "",
        anchorImageID: Int? = nil,
        clientToken: String? = nil
    ) -> [String: Any] {
        let resolvedDuration = durationMs ?? Int(((song.duration ?? 0) * 1000).rounded())
        var payload: [String: Any] = [
            "song_id": song.id,
            "title": song.title,
            "artist": song.artist,
            "album": song.album,
            "album_id": song.albumId ?? "",
            "orientation": orientation,
            "narrative_mode": narrativeMode.rawValue,
            "dialogue_mode": "none",
            "duration_ms": max(0, resolvedDuration)
        ]
        if !styleKey.isEmpty && styleKey != "auto" {
            payload["style_key"] = styleKey
        }
        if let stylePool, !stylePool.isEmpty {
            payload["style_pool"] = stylePool
        }
        if !subject.isEmpty {
            payload["subject"] = subject
        }
        if let cast, !cast.isEmpty {
            var encodedCast: [String: Any] = [:]
            for (k, v) in cast {
                if let list = v { encodedCast[k] = list } else { encodedCast[k] = NSNull() }
            }
            payload["cast"] = encodedCast
        }
        if let outfit, !outfit.isEmpty {
            payload["outfit"] = outfit
        }
        if let sceneCount {
            payload["scene_count"] = max(2, min(8, sceneCount))
        }
        let cleanNote = note.trimmingCharacters(in: .whitespacesAndNewlines)
        if !cleanNote.isEmpty {
            payload["note"] = cleanNote
        }
        if let anchorImageID, anchorImageID > 0 {
            payload["anchor_image_id"] = anchorImageID
        }
        if let clientToken, !clientToken.isEmpty {
            payload["client_token"] = clientToken
        }
        return payload
    }

    func fetchSongArtStories(
        songID: String,
        orientation: String = "portrait",
        limit: Int = 20,
        token: String
    ) async throws -> [SongArtStory] {
        var query: [String: String] = ["limit": String(max(1, min(50, limit)))]
        if !songID.isEmpty { query["song_id"] = songID }
        if !orientation.isEmpty { query["orientation"] = orientation }
        let res: SongArtStoriesResponse = try await get("song-art/stories", query: query, token: token)
        return res.stories
    }

    func createSongArtStory(
        song: Song,
        orientation: String = "portrait",
        narrativeMode: SongArtNarrativeMode = .auto,
        styleKey: String = "",
        stylePool: [String]? = nil,
        subject: String = "",
        cast: [String: [String]?]? = nil,
        outfit: String? = nil,
        sceneCount: Int? = nil,
        durationMs: Int? = nil,
        note: String = "",
        anchorImageID: Int? = nil,
        clientToken: String? = nil,
        token: String
    ) async throws -> SongArtStoryEnvelope {
        let payload = Self.makeStoryCreatePayload(
            song: song, orientation: orientation, narrativeMode: narrativeMode,
            styleKey: styleKey, stylePool: stylePool, subject: subject, cast: cast,
            outfit: outfit,
            sceneCount: sceneCount, durationMs: durationMs, note: note,
            anchorImageID: anchorImageID, clientToken: clientToken
        )
        return try await post("song-art/stories", json: payload, token: token, timeout: 40)
    }

    func getSongArtStory(storyID: Int, token: String) async throws -> SongArtStoryEnvelope {
        try await get("song-art/stories/\(storyID)", token: token)
    }

    func branchSongArtStory(storyID: Int, fromScene: Int, note: String = "", token: String) async throws -> SongArtStoryEnvelope {
        var payload: [String: Any] = ["from_scene": fromScene]
        let clean = note.trimmingCharacters(in: .whitespacesAndNewlines)
        if !clean.isEmpty { payload["note"] = clean }
        return try await post("song-art/stories/\(storyID)/branch", json: payload, token: token, timeout: 40)
    }

    func redrawSongArtStoryScene(storyID: Int, sceneNo: Int, note: String = "", token: String) async throws -> SongArtStoryEnvelope {
        var payload: [String: Any] = [:]
        let clean = note.trimmingCharacters(in: .whitespacesAndNewlines)
        if !clean.isEmpty { payload["note"] = clean }
        return try await post("song-art/stories/\(storyID)/scenes/\(sceneNo)/redraw", json: payload, token: token, timeout: 35)
    }

    func deleteSongArtStory(storyID: Int, token: String) async throws {
        _ = try await send(request(endpoint("song-art/stories/\(storyID)"), token: token, method: "DELETE"))
    }
}

extension MusicHTTP {
    // MARK: - Lineups & Character Reference Deck

    func fetchSongArtLineups(includeHistory: Bool = false, token: String) async throws -> [SongArtLineup] {
        let res: SongArtLineupsResponse = try await get("song-art/lineups", query: includeHistory ? ["history": "1"] : [:], token: token)
        return res.lineups
    }

    func saveSongArtLineup(operation: String, roles: [SongArtLineupRole], token: String) async throws -> [SongArtLineup] {
        let res: SongArtLineupsResponse = try await post("song-art/lineups", json: [
            "operation": operation,
            "roles": roles.map { ["team": $0.team, "name": $0.name] }
        ], token: token)
        return res.lineups
    }

    func fetchSongArtDeck(
        songID: String,
        title: String = "",
        artist: String = "",
        album: String = "",
        token: String
    ) async throws -> SongArtDeckResponse {
        var query: [String: String] = [:]
        if !title.isEmpty { query["title"] = title }
        if !artist.isEmpty { query["artist"] = artist }
        if !album.isEmpty { query["album"] = album }
        return try await get("song-art/\(songID)/deck", query: query, token: token)
    }

    func searchSongArtDeck(
        songID: String,
        query: String,
        title: String = "",
        artist: String = "",
        album: String = "",
        token: String
    ) async throws -> SongArtDeckSearchResponse {
        try await post("song-art/\(songID)/deck/search", json: [
            "query": query, "title": title, "artist": artist, "album": album
        ], token: token, timeout: 35)
    }

    func saveSongArtDeck(
        songID: String,
        scope: String,
        characterName: String = "",
        imageIDs: [Int] = [],
        imageURLs: [String] = [],
        dataURL: String = "",
        clearArtist: Bool = false,
        title: String = "",
        artist: String = "",
        album: String = "",
        token: String
    ) async throws -> SongArtDeckResponse {
        var payload: [String: Any] = [
            "scope": scope,
            "character_name": characterName,
            "image_ids": Array(imageIDs.prefix(SongArtDeckResponse.maxLockedLooks)),
            "image_urls": Array(imageURLs.prefix(SongArtDeckResponse.maxLockedLooks)),
            "clear_artist": clearArtist,
            "title": title, "artist": artist, "album": album
        ]
        if !dataURL.isEmpty { payload["data_url"] = dataURL }
        return try await post("song-art/\(songID)/deck", json: payload, token: token, timeout: 40)
    }

    // MARK: - Album Prefs & Batch Fill

    func fetchAlbumArtPrefs(albumID: String, token: String) async throws -> SongArtAlbumPrefs {
        try await get("song-art/albums/\(albumID)/prefs", token: token)
    }

    func saveAlbumArtPrefs(
        albumID: String,
        albumName: String = "",
        artistName: String = "",
        styleKey: String? = nil,
        subject: String? = nil,
        token: String
    ) async throws -> SongArtAlbumPrefs {
        var payload: [String: Any] = ["album_name": albumName, "artist_name": artistName]
        if let styleKey { payload["style_key"] = styleKey }
        if let subject { payload["subject"] = subject }
        return try await post("song-art/albums/\(albumID)/prefs", json: payload, token: token)
    }

    func fillAlbumArt(
        albumID: String,
        albumName: String = "",
        artistName: String = "",
        songs: [Song],
        styleKey: String = "",
        token: String
    ) async throws -> SongArtAlbumFillResponse {
        var payload: [String: Any] = [
            "album_name": albumName,
            "artist_name": artistName,
            "songs": songs.map { ["id": $0.id, "title": $0.title, "artist": $0.artist, "album": $0.album] }
        ]
        if !styleKey.isEmpty { payload["style_key"] = styleKey }
        return try await post("song-art/albums/\(albumID)/fill", json: payload, token: token, timeout: 40)
    }

    // MARK: - Archive, Gallery Filtering & Settings

    func archiveSongArtImage(imageID: Int, archived: Bool, songID: String? = nil, token: String) async throws -> SongArtArchiveResponse {
        var payload: [String: Any] = ["archived": archived]
        if let songID, !songID.isEmpty { payload["song_id"] = songID }
        return try await post("song-art/images/\(imageID)/archive", json: payload, token: token)
    }

    func saveSongArtDefects(
        imageID: Int,
        defectTags: [String],
        rating: Int? = nil,
        archive: Bool = false,
        songID: String? = nil,
        token: String
    ) async throws -> SongArtDefectsResponse {
        var payload: [String: Any] = [
            "defect_tags": defectTags,
            "archive": archive
        ]
        if let rating { payload["rating"] = max(0, min(5, rating)) }
        if let songID, !songID.isEmpty { payload["song_id"] = songID }
        return try await post("song-art/images/\(imageID)/defects", json: payload, token: token)
    }

    func saveSongArtTasteTags(
        imageID: Int,
        tasteTags: [String]? = nil,
        defectTags: [String]? = nil,
        rating: Int? = nil,
        songID: String? = nil,
        token: String
    ) async throws -> SongArtTasteResponse {
        var payload: [String: Any] = [:]
        if let tasteTags { payload["taste_tags"] = tasteTags }
        if let defectTags { payload["defect_tags"] = defectTags }
        if let rating { payload["rating"] = max(0, min(5, rating)) }
        if let songID, !songID.isEmpty { payload["song_id"] = songID }
        return try await post("song-art/images/\(imageID)/taste", json: payload, token: token)
    }

    func fetchSongArtTasteDNA(token: String) async throws -> SongArtTasteDNAResponse {
        try await get("song-art/taste-dna", token: token)
    }

    func saveSongArtTasteDNA(
        enabled: Bool? = nil,
        summary: String? = nil,
        userNote: String? = nil,
        autoEvolve: Bool? = nil,
        token: String
    ) async throws -> SongArtTasteDNAResponse {
        var payload: [String: Any] = [:]
        if let enabled { payload["enabled"] = enabled }
        if let summary { payload["summary"] = summary }
        if let userNote { payload["user_note"] = userNote }
        if let autoEvolve { payload["auto_evolve"] = autoEvolve }
        return try await post("song-art/taste-dna", json: payload, token: token)
    }

    func analyzeSongArtTasteDNA(token: String) async throws -> SongArtTasteDNAAnalyzeResponse {
        try await post("song-art/taste-dna/analyze", json: [:], token: token, timeout: 70)
    }

    func fetchSongArtVisualPresets(token: String) async throws -> SongArtVisualPresetsResponse {
        try await get("song-art/presets", token: token)
    }

    func mutateSongArtVisualPresets(_ payload: [String: Any], token: String) async throws -> SongArtVisualPresetsResponse {
        try await post("song-art/presets", json: payload, token: token)
    }

    func fetchSongArtGallery(
        filter: String = "all",
        orientation: String = "",
        style: String = "",
        albumID: String = "",
        artist: String = "",
        query: String = "",
        limit: Int = 90,
        offset: Int = 0,
        token: String
    ) async throws -> SongArtGalleryResponse {
        var params: [String: String] = [
            "filter": filter.isEmpty ? "all" : filter,
            "limit": String(max(1, min(240, limit))),
            "offset": String(max(0, offset))
        ]
        if !orientation.isEmpty { params["orientation"] = orientation }
        if !style.isEmpty { params["style"] = style }
        if !albumID.isEmpty { params["album_id"] = albumID }
        if !artist.isEmpty { params["artist"] = artist }
        let cleanQ = query.trimmingCharacters(in: .whitespacesAndNewlines)
        if !cleanQ.isEmpty { params["q"] = cleanQ }
        return try await get("song-art/gallery", query: params, token: token)
    }

    func fetchSongArtSettings(orientation: String = "portrait", token: String) async throws -> SongArtSettingsResponse {
        try await get("song-art/settings", query: orientation.isEmpty ? [:] : ["orientation": orientation], token: token)
    }

    func saveSongArtSettings(_ payload: [String: Any], token: String) async throws -> SongArtSettingsResponse {
        try await post("song-art/settings", json: payload, token: token)
    }
}
