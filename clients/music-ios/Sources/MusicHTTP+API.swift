import Foundation

extension MusicHTTP {
    func coverURL(_ id: String, size: Int = 640) -> URL {
        endpoint("cover", id: id, query: ["size": String(size)])
    }

    func absoluteURL(path: String) -> URL? {
        if path.hasPrefix("https://") || path.hasPrefix("http://") {
            return URL(string: path)
        }
        return URL(string: path, relativeTo: server)?.absoluteURL
    }

    func catalog(etag: String?, token: String) async throws -> CatalogSnapshot? {
        var req = request(endpoint("catalog"), token: token)
        if let etag, !etag.isEmpty {
            req.setValue(etag, forHTTPHeaderField: "If-None-Match")
        }
        let (data, response) = try await session.data(for: req)
        guard let http = response as? HTTPURLResponse else { throw MusicHTTPError.invalidResponse }
        if http.statusCode == 304 { return nil }
        guard (200..<300).contains(http.statusCode) else { throw MusicHTTPError.status(http.statusCode) }
        return try JSONDecoder().decode(CatalogSnapshot.self, from: data)
    }

    func radioStations(token: String) async throws -> RadioStationsResponse {
        try await get("radio/stations", token: token)
    }

    func radioNext(station: String, style: String?, exclude: [String], excludeSongs: [[String: String]] = [],
                   now: Song?, count: Int = 12, refresh: Bool = false, promptSpecJSON: Data? = nil, token: String) async throws -> RadioBatchResponse {
        var payload: [String: Any] = [
            "station": station,
            "count": count,
            "refresh": refresh,
            "exclude": Array(exclude.suffix(400))
        ]
        if !excludeSongs.isEmpty { payload["exclude_songs"] = Array(excludeSongs.prefix(200)) }
        if let style, !style.isEmpty { payload["style"] = style }
        if let now { payload["now"] = ["id": now.id, "title": now.title, "artist": now.artist, "album": now.album] }
        if let promptSpecJSON, let specObj = try? JSONSerialization.jsonObject(with: promptSpecJSON) {
            payload["prompt_spec"] = specObj
        }
        return try await post("radio/next", json: payload, token: token)
    }

    func radioFeedback(station: String, style: String?, song: Song, action: String = "dislike",
                       exclude: [String], excludeSongs: [[String: String]] = [],
                       promptSpecJSON: Data? = nil, token: String) async throws -> RadioBatchResponse {
        var payload: [String: Any] = [
            "station": station,
            "action": action,
            "song": ["id": song.id, "title": song.title, "artist": song.artist, "album": song.album],
            "exclude": Array(exclude.suffix(400))
        ]
        if !excludeSongs.isEmpty { payload["exclude_songs"] = Array(excludeSongs.prefix(200)) }
        if let promptSpecJSON, let specObj = try? JSONSerialization.jsonObject(with: promptSpecJSON) {
            payload["prompt_spec"] = specObj
        }
        if let style, !style.isEmpty { payload["style"] = style }
        return try await post("radio/feedback", json: payload, token: token)
    }

    private static let allowedPlaySources: Set<String> = [
        "search", "library", "playlist", "album", "artist",
        "radio", "radio_feedback", "foryou_daily", "foryou_fresh",
        "nijika", "online", "external"
    ]

    private static func normalizedPlaySource(_ raw: String?) -> String {
        guard let trimmed = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !trimmed.isEmpty else {
            return ""
        }
        let mapped: String
        switch trimmed {
        case "pick":
            mapped = "nijika"
        case "favorites", "recent", "history", "gallery", "batch":
            mapped = "library"
        default:
            mapped = trimmed
        }
        let clipped = String(mapped.prefix(64))
        return allowedPlaySources.contains(clipped) ? clipped : ""
    }

    private static func normalizedRecBatch(_ raw: String?) -> String {
        guard let trimmed = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !trimmed.isEmpty else {
            return ""
        }
        return String(trimmed.prefix(64))
    }

    func musicMoments(token: String) async throws -> MusicMomentsResponse {
        try await get("moment", token: token)
    }

    func setMusicMoment(song: Song, kind: MusicMomentKind, token: String) async throws -> MusicMomentSetResponse {
        try await post("moment", json: [
            "song_id": song.id, "title": song.title, "artist": song.artist, "kind": kind.rawValue
        ], token: token)
    }

    func reportRecPresented(items: [RecPresentedItem], token: String) async throws -> RecPresentedResponse {
        var cleaned: [RecPresentedItem] = []
        var seen: Set<String> = []
        for item in items {
            let batch = Self.normalizedRecBatch(item.batch)
            let songId = item.songId.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !batch.isEmpty, !songId.isEmpty else { continue }
            let key = "\(batch):\(songId)"
            guard seen.insert(key).inserted else { continue }
            cleaned.append(RecPresentedItem(batch: batch, songId: String(songId.prefix(160))))
            if cleaned.count >= 50 { break }
        }
        guard !cleaned.isEmpty else { return RecPresentedResponse(ok: true, marked: 0) }
        struct Payload: Encodable { let items: [RecPresentedItem] }
        let body = try JSONEncoder().encode(Payload(items: cleaned))
        let (data, _) = try await send(request(endpoint("recs/presented"), token: token, method: "POST", jsonBody: body))
        return try JSONDecoder().decode(RecPresentedResponse.self, from: data)
    }

    func avoidSong(_ song: Song, on: Bool = true, token: String) async throws {
        try await postVoid("avoid", json: ["song_id": song.id, "title": song.title, "artist": song.artist, "on": on], token: token)
    }

    func forYou(refresh: Bool = false, token: String) async throws -> ForYouResponse {
        try await get("foryou", query: refresh ? ["refresh": "1"] : [:], token: token, timeout: 35)
    }

    func refreshDailyPick(again: Bool = true, fast: Bool = true, token: String) async throws -> DailyPickRefreshResponse {
        try await post("foryou/daily", json: ["again": again, "fast": fast], token: token, timeout: 40)
    }

    func setRecStyle(_ style: String, token: String) async throws {
        try await postVoid("rec-style", json: ["style": style], token: token)
    }

    func album(_ id: String, token: String) async throws -> AlbumDetailResponse {
        try await get("album", id: id, token: token)
    }

    func artist(_ id: String, token: String) async throws -> ArtistDetailResponse {
        try await get("artist", id: id, token: token)
    }

    func playlist(_ id: String, token: String) async throws -> PlaylistDetailResponse {
        try await get("playlist", id: id, token: token)
    }

    func search(_ query: String, token: String) async throws -> MusicSearchResponse {
        try await get("search", query: ["q": query], token: token)
    }

    func star(_ id: String, on: Bool, kind: String = "song", title: String? = nil, artist: String? = nil, duration: Double? = nil, token: String) async throws {
        var payload: [String: Any] = ["on": on, "kind": kind]
        if let title, !title.isEmpty { payload["title"] = title }
        if let artist, !artist.isEmpty { payload["artist"] = artist }
        if let duration, duration > 0 { payload["duration"] = duration }
        try await postVoid("star", id: id, json: payload, token: token)
    }

    func scrobble(_ id: String, token: String) async throws {
        try await postVoid("scrobble", id: id, token: token)
    }

    func scrobble(_ song: Song, token: String) async throws {
        let payload: [String: Any] = song.isOnline
            ? ["title": song.title, "artist": song.artist, "duration": song.knownDuration]
            : [:]
        try await postVoid("scrobble", id: song.id, json: payload, token: token)
    }

    func recordPlay(_ item: ScrobbleOutboxItem, token: String) async throws {
        var songDict: [String: Any] = [
            "id": item.song.id, "title": item.song.title, "artist": item.song.artist,
            "album": item.song.album, "duration": item.duration
        ]
        if let aid = item.song.albumId { songDict["albumId"] = aid }
        let endedMS = item.endedMS ?? (item.startedMS + max(0, item.listened) * 1000.0)
        let queuedBy = item.queuedBy == "nijika" ? "nijika" : "user"
        let startedBy = ["user", "nijika", "auto"].contains(item.startedBy) ? item.startedBy : "user"
        let rawPlaySource: String? = {
            if let s = item.playSource?.trimmingCharacters(in: .whitespacesAndNewlines), !s.isEmpty { return s }
            let fallback = item.song.effectivePlaySource
            return fallback.isEmpty ? nil : fallback
        }()
        let playSource = Self.normalizedPlaySource(rawPlaySource)
        let recBatch = Self.normalizedRecBatch(item.recBatch ?? item.song.recBatch)
        let payload: [String: Any] = [
            "play_id": item.id,
            "song": songDict,
            "duration": item.duration,
            "listened": item.listened,
            "position": item.position,
            "reason": item.reason,
            "resumed": item.resumed,
            "started_ms": item.startedMS,
            "ended_ms": endedMS,
            "queued_by": queuedBy,
            "started_by": startedBy,
            "play_source": playSource,
            "rec_batch": recBatch
        ]
        let body = try JSONSerialization.data(withJSONObject: payload)
        _ = try await send(request(endpoint("plays"), token: token, method: "POST", jsonBody: body))
    }

    func lyrics(_ songID: String, refresh: Bool = false, token: String) async throws -> LyricsDocument {
        try await get("lyrics", id: songID, query: refresh ? ["refresh": "1"] : [:], token: token, timeout: 50)
    }

    func lyricCandidates(_ songID: String, title: String = "", artist: String = "", token: String) async throws -> [LyricCandidate] {
        var query: [String: String] = [:]
        if !title.isEmpty { query["title"] = title }
        if !artist.isEmpty { query["artist"] = artist }
        let res: LyricCandidatesResponse = try await get("lyrics/\(songID)/candidates", query: query, token: token, timeout: 45)
        return res.candidates
    }

    func checkLyricCandidates(_ songID: String, title: String = "", artist: String = "", token: String) async throws -> LyricCandidateCheckResponse {
        var query: [String: String] = [:]
        if !title.isEmpty { query["title"] = title }
        if !artist.isEmpty { query["artist"] = artist }
        return try await post("lyrics/\(songID)/candidates/check", query: query, json: [:], token: token, timeout: 45)
    }

    func prewarmOnline(_ songID: String, token: String) async throws -> Bool {
        struct PrewarmResponse: Decodable { let ok: Bool? }
        let res: PrewarmResponse = try await get("online/prewarm", id: songID, token: token, timeout: 15)
        return res.ok == true
    }

    func onlineSearch(_ query: String, sources: String = "all", token: String) async throws -> OnlineSearchResponse {
        try await get("online/search", query: ["q": query, "local": "0", "sources": sources, "type": "all"], token: token, timeout: 35)
    }

    func ingestSubmit(song: Song, force: Bool = false, playlistID: String? = nil, token: String) async throws -> IngestSubmitResponse {
        var payload: [String: Any] = [
            "kind": "track",
            "ref": song.id,
            "title": song.title,
            "artist": song.artist,
            "duration": song.knownDuration,
            "force": force,
            "labels": ["title": song.title, "artist": song.artist, "album": song.album]
        ]
        if let playlistID, !playlistID.isEmpty {
            payload["playlist_id"] = playlistID
        }
        return try await post("ingest/submit", json: payload, token: token)
    }

    func retryIngestJob(_ job: IngestJob, resetSource: Bool = false, token: String) async throws {
        var payload: [String: Any] = ["reset_source": resetSource]
        if let batch = job.batch, !batch.isEmpty, let key = job.key, !key.isEmpty {
            payload["batch"] = batch
            payload["key"] = key
        } else {
            payload["job_id"] = job.id
        }
        try await postVoid("ingest/retry", json: payload, token: token)
    }

    static func makeIngestControlPayload(
        job: IngestJob,
        action: IngestJobControlAction,
        reason: String = ""
    ) -> [String: Any] {
        var payload: [String: Any] = ["action": action.rawValue]
        if let batch = job.batch, !batch.isEmpty, let key = job.key, !key.isEmpty {
            payload["batch"] = batch
            payload["key"] = key
        } else {
            payload["job_id"] = job.id
        }
        let cleanReason = String(reason.trimmingCharacters(in: .whitespacesAndNewlines).prefix(120))
        if !cleanReason.isEmpty {
            payload["reason"] = cleanReason
        }
        return payload
    }

    func controlIngestJob(
        _ job: IngestJob,
        action: IngestJobControlAction,
        reason: String = "",
        token: String
    ) async throws {
        let payload = Self.makeIngestControlPayload(job: job, action: action, reason: reason)
        try await postVoid("ingest/control", json: payload, token: token)
    }

    func sayAbout(songID: String, token: String) async throws -> MusicSayResponse {
        try await post("say", json: ["trigger": "about", "song_id": songID], token: token, timeout: 40)
    }

    func ingestJobs(limit: Int = 80, token: String) async throws -> IngestJobsResponse {
        try await get("ingest/jobs", query: ["limit": String(limit)], token: token)
    }

    func artistPage(_ id: String, token: String) async throws -> MergedArtistResponse {
        try await get("artist-page", id: id, token: token)
    }

    func artistOnline(libraryID: String?, provider: String? = nil, onlineID: String? = nil,
                      name: String? = nil, sources: String? = nil, deep: Bool = false,
                      token: String) async throws -> MergedArtistResponse {
        var query: [String: String] = ["deep": deep ? "1" : "0"]
        if let libraryID, !libraryID.isEmpty { query["library"] = libraryID }
        if let provider, !provider.isEmpty { query["provider"] = provider }
        if let onlineID, !onlineID.isEmpty { query["id"] = onlineID }
        if let name, !name.isEmpty { query["name"] = name }
        if let sources, !sources.isEmpty { query["sources"] = sources }
        return try await get("artist-online", query: query, token: token, timeout: 40)
    }

    func artistLookup(name: String, token: String) async throws -> ArtistLookupResponse {
        try await get("artist-lookup", query: ["name": name], token: token)
    }

    func setSongArtCover(_ songID: String, imageID: Int, token: String) async throws {
        try await postVoid("song-art/\(songID)/cover", json: ["image_id": imageID], token: token)
    }

    func similarSongs(_ songID: String, limit: Int = 20, token: String) async throws -> [Song] {
        let res: SimilarSongsResponse = try await get("audio/similar", id: songID, query: ["limit": String(limit)], token: token)
        return res.songs
    }

    // MARK: - Playlist CRUD, NetEase/Online Discovery, History, Taste, AutoContinue, AI Tune & MV

    func createPlaylist(name: String, songIDs: [String] = [], token: String) async throws -> PlaylistCreateResponse {
        var payload: [String: Any] = ["name": name]
        if !songIDs.isEmpty { payload["song_ids"] = songIDs }
        return try await post("playlists", json: payload, token: token)
    }

    func editPlaylist(_ id: String, rename: String? = nil, add: [String]? = nil,
                      remove: (index: Int, songID: String)? = nil,
                      move: (from: Int, to: Int, songID: String, orderHash: String)? = nil,
                      token: String) async throws -> PlaylistEditResponse {
        var payload: [String: Any] = [:]
        if let rename { payload["name"] = rename }
        if let add, !add.isEmpty { payload["add"] = add }
        if let remove { payload["remove"] = ["index": remove.index, "song_id": remove.songID] }
        if let move {
            payload["move"] = ["from": move.from, "to": move.to, "song_id": move.songID, "order_hash": move.orderHash]
        }
        return try await post("playlist", id: id, json: payload, token: token)
    }

    func deletePlaylist(_ id: String, token: String) async throws {
        _ = try await send(request(endpoint("playlist", id: id), token: token, method: "DELETE"))
    }

    func cancelPlaylistWait(playlistID: String, waitID: Int, token: String) async throws {
        try await postVoid("playlist/\(playlistID)/waits/\(waitID)/cancel", json: [:], token: token)
    }

    func onlineHome(refresh: Bool = false, token: String) async throws -> OnlineHomeResponse {
        try await get("online/home", query: refresh ? ["refresh": "1"] : [:], token: token, timeout: 35)
    }

    func onlineBrowse(kind: String, id: String? = nil, provider: String? = nil, category: String? = nil,
                      queryText: String? = nil, offset: Int = 0, batches: Int? = nil, refresh: Bool = false,
                      token: String) async throws -> OnlinePageBucket {
        var query: [String: String] = ["kind": kind]
        if let id, !id.isEmpty { query["id"] = id }
        if let provider, !provider.isEmpty { query["provider"] = provider }
        if let category, !category.isEmpty { query["category"] = category }
        if let queryText, !queryText.isEmpty { query["q"] = queryText }
        if offset > 0 { query["offset"] = String(offset) }
        if let batches, batches > 0 { query["batches"] = String(batches) }
        if refresh { query["refresh"] = "1" }
        return try await get("online/browse", query: query, token: token, timeout: 35)
    }

    func radioTune(prompt: String, token: String) async throws -> RadioBatchResponse {
        try await post("radio/tune", json: ["prompt": prompt], token: token, timeout: 35)
    }

    func musicHistory(token: String) async throws -> MusicHistoryResponse {
        try await get("history", token: token)
    }

    func musicTaste(token: String) async throws -> MusicTasteResponse {
        try await get("taste", token: token)
    }

    func autoContinueStatus(token: String) async throws -> Bool {
        let res: AutoContinueToggleResponse = try await get("autocontinue", token: token)
        return res.on
    }

    func setAutoContinue(on: Bool, token: String) async throws -> Bool {
        let res: AutoContinueToggleResponse = try await post("autocontinue", json: ["on": on], token: token)
        return res.on
    }

    func fetchAutoContinue(now: Song?, queueIDs: [String], token: String) async throws -> [Song] {
        var payload: [String: Any] = ["queue": Array(queueIDs.suffix(200)), "exclude": Array(queueIDs.suffix(200))]
        if let now { payload["now"] = ["id": now.id, "title": now.title, "artist": now.artist] }
        let res: AutoContinueBatchResponse = try await post("continue", json: payload, token: token, timeout: 35)
        return res.songs
    }

    func songMV(_ songID: String, token: String) async throws -> SongMVResponse {
        try await get("mv", id: songID, token: token, timeout: 25)
    }

    func songArtSettings(token: String) async throws -> SongArtSettingsResponse {
        try await get("song-art/settings", token: token)
    }

    func drawSongArtBatch(song: Song, subjects: [String], styles: [String], count: Int,
                          note: String, chips: [String], size: String, token: String) async throws -> SongArtDrawResponse {
        var payload: [String: Any] = [
            "song_id": song.id, "title": song.title, "artist": song.artist, "album": song.album,
            "album_id": song.albumId ?? "", "cover_id": song.resolvedCoverID ?? "",
            "count": max(1, min(4, count)), "mode": "diff", "size": size
        ]
        if !subjects.isEmpty { payload["subjects"] = subjects }
        if !styles.isEmpty { payload["styles"] = styles }
        if !note.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { payload["note"] = note }
        if !chips.isEmpty { payload["chips"] = chips }
        return try await post("song-art/batch", json: payload, token: token, timeout: 30)
    }

    func songArtGallery(limit: Int = 80, orientation: String? = nil, filter: String? = nil,
                        offset: Int = 0, token: String) async throws -> SongArtGalleryResponse {
        var query: [String: String] = ["limit": String(limit)]
        if let orientation, !orientation.isEmpty { query["orientation"] = orientation }
        if let filter, !filter.isEmpty { query["filter"] = filter }
        if offset > 0 { query["offset"] = String(offset) }
        return try await get("song-art/gallery", query: query, token: token)
    }

    func deleteSongArt(imageID: Int, songID: String, token: String) async throws {
        try await postVoid("song-art/images/\(imageID)/delete", json: ["song_id": songID], token: token)
    }

    func rateSongArt(imageID: Int, rating: Int, token: String) async throws {
        try await postVoid("song-art/images/\(imageID)/rate", json: ["rating": rating], token: token)
    }

    func repairSongArt(imageID: Int, note: String, songID: String? = nil, token: String) async throws -> SongArtRepairResponse {
        var payload: [String: Any] = ["note": note]
        if let songID, !songID.isEmpty { payload["song_id"] = songID }
        return try await post("song-art/images/\(imageID)/repair", json: payload, token: token, timeout: 30)
    }

    func broughtSongs(token: String) async throws -> BroughtResponse {
        try await get("brought", token: token)
    }

    func triggerBringNewSongs(token: String) async throws -> BringTriggerResponse {
        try await post("bring", token: token)
    }

    func ingestAlbum(albumID: String, provider: String, title: String, artist: String, token: String) async throws -> IngestSubmitResponse {
        try await post("ingest/submit", json: [
            "kind": "album", "album_id": albumID, "provider": provider,
            "labels": ["album": title, "artist": artist]
        ], token: token)
    }

    func youtubePlan(url: String, token: String) async throws -> YouTubePlanResponse {
        try await get("ingest/youtube-plan", query: ["url": url], token: token, timeout: 40)
    }

    func ingestYouTube(url: String, title: String, artist: String, force: Bool = false, token: String) async throws -> IngestSubmitResponse {
        try await post("ingest/submit", json: [
            "kind": "youtube", "youtube_url": url, "force": force,
            "labels": ["title": title, "artist": artist]
        ], token: token)
    }

    func chooseLyrics(_ songID: String, candidateID: String, token: String) async throws -> LyricsDocument {
        try await post("lyrics/\(songID)/choose", json: ["id": candidateID], token: token)
    }

    func setLyricOffset(_ songID: String, offsetMS: Int, cid: String?, token: String) async throws {
        var payload: [String: Any] = ["offset_ms": offsetMS]
        if let cid, !cid.isEmpty { payload["cid"] = cid }
        try await postVoid("lyrics/\(songID)/offset", json: payload, token: token)
    }

    func setLyricsHidden(_ songID: String, hidden: Bool, token: String) async throws {
        try await postVoid("lyrics/\(songID)/visibility", json: ["hidden": hidden], token: token)
    }

    func handoff(token: String) async throws -> HandoffPayload? {
        let env: HandoffEnvelope = try await get("handoff", token: token)
        return env.handoff
    }

    static func handoffWindow(queue: [Song], queueIndex: Int, limit: Int = 120) -> (songs: [Song], index: Int) {
        guard !queue.isEmpty else { return ([], 0) }
        let clamped = min(max(queueIndex, 0), queue.count - 1)
        if queue.count <= limit {
            return (queue, clamped)
        }
        let maxStart = queue.count - limit
        let start = min(max(0, clamped - (limit / 3)), maxStart)
        let slice = Array(queue[start..<(start + limit)])
        return (slice, clamped - start)
    }

    func saveHandoff(device: String = "iphone-yinqi", song: Song?, queue: [Song], queueIndex: Int, position: Double, duration: Double,
                     playing: Bool, repeatMode: RepeatMode, sessionID: String? = nil, pauseOthers: Bool = false, token: String) async throws {
        let windowed = Self.handoffWindow(queue: queue, queueIndex: queueIndex)
        let payload = HandoffPayload(
            device: device, song: song, queue: windowed.songs,
            queueIndex: windowed.index,
            position: position, duration: duration,
            status: playing ? "playing" : "paused", repeat: repeatMode.rawValue, updatedAt: nil
        )
        let rawBody = try JSONEncoder().encode(payload)
        let body: Data
        if pauseOthers, let sessionID, !sessionID.isEmpty,
           var dict = (try? JSONSerialization.jsonObject(with: rawBody)) as? [String: Any] {
            dict["pause_others"] = true
            dict["session_id"] = sessionID
            body = try JSONSerialization.data(withJSONObject: dict)
        } else {
            body = rawBody
        }
        _ = try await send(request(endpoint("handoff"), token: token, method: "POST", jsonBody: body))
    }

    func songMemory(
        songID: String,
        title: String,
        artist: String,
        album: String,
        token: String
    ) async throws -> SongMemoryResponse {
        var query: [String: String] = [:]
        if !title.isEmpty { query["title"] = title }
        if !artist.isEmpty { query["artist"] = artist }
        if !album.isEmpty { query["album"] = album }
        return try await get("song/\(songID)/memory", query: query, token: token)
    }

    func addSongNote(
        songID: String,
        title: String,
        artist: String,
        album: String,
        quote: String,
        token: String
    ) async throws -> SongNoteCreateResponse {
        try await post(
            "song/\(songID)/notes",
            json: ["title": title, "artist": artist, "album": album, "quote": quote],
            token: token
        )
    }

    func reportMusicSessionHeartbeat(
        sessionID: String,
        state: [String: Any],
        enabled: Bool = true,
        token: String
    ) async throws -> [MusicSessionCommand] {
        let res: MusicSessionHeartbeatResponse = try await post(
            "sessions/\(sessionID)",
            json: ["state": state, "enabled": enabled],
            token: token
        )
        return res.commands
    }

    func acknowledgeMusicCommand(
        sessionID: String,
        commandID: Int,
        ok: Bool,
        detail: String = "",
        token: String
    ) async throws {
        try await postVoid(
            "sessions/\(sessionID)/commands/\(commandID)",
            json: ["ok": ok, "detail": detail],
            token: token
        )
    }

    func avoidList(token: String) async throws -> [AvoidSongItem] {
        let res: AvoidListResponse = try await get("avoid", token: token)
        return res.songs
    }

    func downloadAudio(target: StreamTarget, token: String?) async throws -> (URL, HTTPURLResponse) {
        var req = URLRequest(url: target.url)
        req.httpMethod = "GET"
        req.httpShouldHandleCookies = false
        req.setValue(Self.userAgent, forHTTPHeaderField: "User-Agent")
        if target.source == .hakoniwa, let token {
            req.setValue("\(Self.activeSessionCookieName)=\(token)", forHTTPHeaderField: "Cookie")
        }
        let (tempURL, response) = try await downloadSession.download(for: req)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            try? FileManager.default.removeItem(at: tempURL)
            let code = (response as? HTTPURLResponse)?.statusCode ?? -1
            throw MusicHTTPError.status(code)
        }
        return (tempURL, http)
    }
}
