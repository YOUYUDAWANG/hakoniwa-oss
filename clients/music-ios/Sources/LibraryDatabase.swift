import Foundation
import GRDB

final class LibraryDatabase: @unchecked Sendable {
    let dbQueue: any DatabaseWriter

    init(path: String? = nil) throws {
        if let path, path != ":memory:" {
            let url = URL(fileURLWithPath: path)
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            var config = Configuration()
            config.busyMode = .timeout(5.0)
            // DatabasePool uses WAL mode so background catalog writes never stall main-thread reads.
            dbQueue = try DatabasePool(path: path, configuration: config)
        } else {
            dbQueue = try DatabaseQueue()
        }
        try migrator.migrate(dbQueue)
    }

    static func defaultPath() -> String {
        let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        return appSupport.appending(components: "Yinqi", "yinqi.sqlite").path
    }

    private var migrator: DatabaseMigrator {
        var migrator = DatabaseMigrator()
        migrator.registerMigration("v1_core") { db in
            try db.create(table: "songs") { t in
                t.column("id", .text).primaryKey()
                t.column("title", .text).notNull()
                t.column("artist", .text).notNull()
                t.column("album", .text).notNull()
                t.column("artist_id", .text)
                t.column("album_id", .text)
                t.column("duration", .double)
                t.column("track", .integer)
                t.column("year", .integer)
                t.column("suffix", .text)
                t.column("bit_rate", .integer)
                t.column("cover_art", .text)
                t.column("starred", .boolean).notNull().defaults(to: false)
                t.column("size", .integer)
                t.column("play_count", .integer).notNull().defaults(to: 0)
                t.column("created", .text)
                t.column("track_gain", .double)
                t.column("track_peak", .double)
            }
            try db.execute(sql: """
                CREATE VIRTUAL TABLE songs_fts USING fts5(
                    song_id UNINDEXED, title, artist, album, tokenize='unicode61'
                );
            """)
            try db.create(table: "albums") { t in
                t.column("id", .text).primaryKey()
                t.column("name", .text).notNull()
                t.column("artist", .text).notNull()
                t.column("artist_id", .text)
                t.column("year", .integer)
                t.column("song_count", .integer)
                t.column("duration", .double)
                t.column("cover_art", .text)
                t.column("starred", .boolean).notNull().defaults(to: false)
                t.column("play_count", .integer).notNull().defaults(to: 0)
                t.column("played", .text)
                t.column("created", .text)
            }
            try db.create(table: "artists") { t in
                t.column("id", .text).primaryKey()
                t.column("name", .text).notNull()
                t.column("album_count", .integer)
                t.column("cover_art", .text)
                t.column("starred", .boolean).notNull().defaults(to: false)
            }
            try db.create(table: "playlists") { t in
                t.column("id", .text).primaryKey()
                t.column("name", .text).notNull()
                t.column("comment", .text)
                t.column("song_count", .integer)
                t.column("duration", .double)
                t.column("cover_art", .text)
            }
            try db.create(table: "playlist_tracks") { t in
                t.column("playlist_id", .text).notNull()
                t.column("position", .integer).notNull()
                t.column("song_id", .text).notNull()
                t.primaryKey(["playlist_id", "position"])
            }
            try db.create(table: "audio_cache") { t in
                t.column("song_id", .text).notNull()
                t.column("variant", .text).notNull()
                t.column("file_size", .integer).notNull()
                t.column("tier", .text).notNull()
                t.column("file_name", .text).notNull()
                t.column("bytes", .integer).notNull()
                t.column("accessed_at", .double).notNull()
                t.column("created_at", .double).notNull()
                t.primaryKey(["song_id", "variant"])
            }
            try db.create(table: "scrobble_outbox") { t in
                t.column("id", .text).primaryKey()
                t.column("payload", .blob).notNull()
                t.column("created_at", .double).notNull()
            }
            try db.create(table: "lyrics_cache") { t in
                t.column("song_id", .text).primaryKey()
                t.column("payload", .blob).notNull()
                t.column("updated_at", .double).notNull()
            }
            try db.create(table: "kv_meta") { t in
                t.column("key", .text).primaryKey()
                t.column("value", .text).notNull()
            }
        }
        migrator.registerMigration("v2_perf_indexes") { db in
            try db.create(index: "idx_songs_album_id", on: "songs", columns: ["album_id"], ifNotExists: true)
            try db.create(index: "idx_songs_artist_id", on: "songs", columns: ["artist_id"], ifNotExists: true)
            try db.create(index: "idx_songs_starred_play_count", on: "songs", columns: ["starred", "play_count"], ifNotExists: true)
            try db.create(index: "idx_albums_artist_id", on: "albums", columns: ["artist_id"], ifNotExists: true)
            try db.create(index: "idx_playlist_tracks_song_id", on: "playlist_tracks", columns: ["song_id"], ifNotExists: true)
            try db.create(index: "idx_audio_cache_tier_accessed", on: "audio_cache", columns: ["tier", "accessed_at"], ifNotExists: true)
        }
        migrator.registerMigration("v3_audio_features") { db in
            try db.alter(table: "songs") { t in
                t.add(column: "album_gain", .double)
                t.add(column: "album_peak", .double)
                t.add(column: "bpm", .double)
                t.add(column: "energy", .integer)
                t.add(column: "calm", .integer)
            }
        }
        return migrator
    }

    // MARK: - Catalog Sync & Queries

    struct HomeSnapshot: Sendable {
        let catalogCount: Int
        let favorites: [Song]
        let starredSongIDs: Set<String>
        let recentSongs: [Song]
        let allAlbums: [Album]
        let recentAlbums: [Album]
        let newestAlbums: [Album]
        let allArtists: [Artist]
        let allPlaylists: [Playlist]
        let playlistCovers: [String: String]
    }

    func replaceCatalog(_ snapshot: CatalogSnapshot, starOverrides: [String: Bool] = [:]) throws {
        try dbQueue.write { db in
            try Self.writeCatalog(snapshot, starOverrides: starOverrides, in: db)
        }
    }

    func replaceCatalogAsync(_ snapshot: CatalogSnapshot, starOverrides: [String: Bool] = [:]) async throws -> HomeSnapshot {
        try await dbQueue.write { db in
            try Self.writeCatalog(snapshot, starOverrides: starOverrides, in: db)
            return try Self.fetchHomeSnapshot(in: db)
        }
    }

    func readHomeSnapshot() -> HomeSnapshot {
        (try? dbQueue.read { db in
            try Self.fetchHomeSnapshot(in: db)
        }) ?? HomeSnapshot(
            catalogCount: 0, favorites: [], starredSongIDs: [], recentSongs: [],
            allAlbums: [], recentAlbums: [], newestAlbums: [],
            allArtists: [], allPlaylists: [], playlistCovers: [:]
        )
    }

    private static func writeCatalog(_ snapshot: CatalogSnapshot, starOverrides: [String: Bool], in db: Database) throws {
        try db.execute(sql: "DELETE FROM songs")
        try db.execute(sql: "DELETE FROM songs_fts")
        try db.execute(sql: "DELETE FROM albums")
        try db.execute(sql: "DELETE FROM artists")
        try db.execute(sql: "DELETE FROM playlists")
        try db.execute(sql: "DELETE FROM playlist_tracks")

        let songStmt = try db.makeStatement(sql: """
            INSERT OR REPLACE INTO songs(
                id, title, artist, album, artist_id, album_id, duration, track, year,
                suffix, bit_rate, cover_art, starred, size, play_count, created,
                track_gain, track_peak, album_gain, album_peak, bpm, energy, calm
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """)
        let ftsStmt = try db.makeStatement(sql: "INSERT INTO songs_fts(song_id, title, artist, album) VALUES (?,?,?,?)")
        for s in snapshot.songs {
            let effectiveStarred = starOverrides[s.id] ?? s.isStarred
            try songStmt.execute(arguments: [
                s.id, s.title, s.artist, s.album, s.artistId, s.albumId, s.duration, s.track, s.year,
                s.suffix, s.bitRate, s.coverArt, effectiveStarred, s.size, s.playCount ?? 0, s.created,
                s.trackGain, s.trackPeak, s.albumGain, s.albumPeak, s.bpm, s.energy, s.calm
            ])
            try ftsStmt.execute(arguments: [s.id, s.title, s.artist, s.album])
        }

        let albumStmt = try db.makeStatement(sql: """
            INSERT OR REPLACE INTO albums(
                id, name, artist, artist_id, year, song_count, duration, cover_art, starred, play_count, played, created
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        """)
        for a in snapshot.albums {
            try albumStmt.execute(arguments: [
                a.id, a.name, a.artist, a.artistId, a.year, a.songCount, a.duration,
                a.coverArt, a.starred == true, a.playCount ?? 0, a.played, a.created
            ])
        }

        let artistStmt = try db.makeStatement(sql: "INSERT OR REPLACE INTO artists(id, name, album_count, cover_art, starred) VALUES (?,?,?,?,?)")
        for ar in snapshot.artists {
            try artistStmt.execute(arguments: [ar.id, ar.name, ar.albumCount, ar.coverArt, ar.starred == true])
        }

        let plStmt = try db.makeStatement(sql: "INSERT OR REPLACE INTO playlists(id, name, comment, song_count, duration, cover_art) VALUES (?,?,?,?,?,?)")
        let ptStmt = try db.makeStatement(sql: "INSERT OR REPLACE INTO playlist_tracks(playlist_id, position, song_id) VALUES (?,?,?)")
        for pl in snapshot.playlists {
            try plStmt.execute(arguments: [pl.id, pl.name, pl.comment, pl.songCount, pl.duration, pl.coverArt])
            for (pos, sid) in (pl.songIds ?? []).enumerated() {
                try ptStmt.execute(arguments: [pl.id, pos, sid])
            }
        }
        try db.execute(
            sql: "INSERT OR REPLACE INTO kv_meta(key, value) VALUES ('catalog_etag', ?)",
            arguments: [snapshot.version]
        )
    }

    private static func fetchHomeSnapshot(in db: Database) throws -> HomeSnapshot {
        let count = try Int.fetchOne(db, sql: "SELECT COUNT(*) FROM songs") ?? 0
        let favorites = try Row.fetchAll(db, sql: "SELECT * FROM songs WHERE starred = 1 ORDER BY play_count DESC, LOWER(title) ASC").map(Self.song(from:))
        let recentSongs = try Row.fetchAll(db, sql: "SELECT * FROM songs ORDER BY play_count DESC, starred DESC, LOWER(title) ASC LIMIT 20").map(Self.song(from:))
        let allAlbums = try Row.fetchAll(db, sql: "SELECT * FROM albums ORDER BY COALESCE(played, '') DESC, play_count DESC, COALESCE(created, '') DESC, LOWER(name) ASC").map(Self.album(from:))
        let newestAlbums = allAlbums.sorted { lhs, rhs in
            let lc = lhs.created ?? ""
            let rc = rhs.created ?? ""
            if lc != rc { return lc > rc }
            return lhs.name.localizedLowercase < rhs.name.localizedLowercase
        }
        let allArtists = try Row.fetchAll(db, sql: "SELECT * FROM artists ORDER BY LOWER(name) ASC").map(Self.artist(from:))
        let allPlaylists = try Row.fetchAll(db, sql: "SELECT * FROM playlists ORDER BY LOWER(name) ASC").map(Self.playlist(from:))
        var playlistCovers: [String: String] = [:]
        let coverRows = try Row.fetchAll(db, sql: """
            SELECT pt.playlist_id, COALESCE(NULLIF(s.cover_art, ''), s.id) AS cid
            FROM playlist_tracks pt
            JOIN songs s ON s.id = pt.song_id
            WHERE pt.position = (
                SELECT MIN(pt2.position) FROM playlist_tracks pt2 WHERE pt2.playlist_id = pt.playlist_id
            )
        """)
        for row in coverRows {
            if let pid: String = row["playlist_id"], let cid: String = row["cid"], !cid.isEmpty {
                playlistCovers[pid] = cid
            }
        }
        return HomeSnapshot(
            catalogCount: count,
            favorites: favorites,
            starredSongIDs: Set(favorites.map(\.id)),
            recentSongs: recentSongs,
            allAlbums: allAlbums,
            recentAlbums: Array(allAlbums.prefix(24)),
            newestAlbums: newestAlbums,
            allArtists: allArtists,
            allPlaylists: allPlaylists,
            playlistCovers: playlistCovers
        )
    }

    func songCount() -> Int {
        (try? dbQueue.read { try Int.fetchOne($0, sql: "SELECT COUNT(*) FROM songs") }) ?? 0
    }

    func allSongs(limit: Int? = nil) -> [Song] {
        (try? dbQueue.read { db in
            if let limit, limit > 0 {
                return try Row.fetchAll(db, sql: "SELECT * FROM songs ORDER BY LOWER(title) ASC LIMIT ?", arguments: [limit]).map(Self.song(from:))
            }
            return try Row.fetchAll(db, sql: "SELECT * FROM songs ORDER BY LOWER(title) ASC").map(Self.song(from:))
        }) ?? []
    }

    func allSongsAsync(limit: Int? = nil) async -> [Song] {
        (try? await dbQueue.read { db in
            if let limit, limit > 0 {
                return try Row.fetchAll(db, sql: "SELECT * FROM songs ORDER BY LOWER(title) ASC LIMIT ?", arguments: [limit]).map(Self.song(from:))
            }
            return try Row.fetchAll(db, sql: "SELECT * FROM songs ORDER BY LOWER(title) ASC").map(Self.song(from:))
        }) ?? []
    }

    func songs(ids: [String]) -> [String: Song] {
        let unique = Array(Set(ids.filter { !$0.isEmpty }))
        guard !unique.isEmpty else { return [:] }
        return (try? dbQueue.read { db in
            try Self.fetchSongsMap(ids: unique, in: db)
        }) ?? [:]
    }

    func songsAsync(ids: [String]) async -> [String: Song] {
        let unique = Array(Set(ids.filter { !$0.isEmpty }))
        guard !unique.isEmpty else { return [:] }
        return (try? await dbQueue.read { db in
            try Self.fetchSongsMap(ids: unique, in: db)
        }) ?? [:]
    }

    private static func fetchSongsMap(ids: [String], in db: Database) throws -> [String: Song] {
        var map: [String: Song] = [:]
        map.reserveCapacity(ids.count)
        let chunkSize = 400
        for start in stride(from: 0, to: ids.count, by: chunkSize) {
            let chunk = Array(ids[start..<min(start + chunkSize, ids.count)])
            let placeholders = Array(repeating: "?", count: chunk.count).joined(separator: ",")
            let rows = try Row.fetchAll(
                db,
                sql: "SELECT * FROM songs WHERE id IN (\(placeholders))",
                arguments: StatementArguments(chunk)
            )
            for row in rows {
                let s = Self.song(from: row)
                map[s.id] = s
            }
        }
        return map
    }

    func downloadedSongs() -> [Song] {
        (try? dbQueue.read { db in
            try Row.fetchAll(db, sql: """
                SELECT * FROM songs WHERE id IN (SELECT song_id FROM audio_cache WHERE tier = 'pinned')
                ORDER BY LOWER(title) ASC
                """).map(Self.song(from:))
        }) ?? []
    }

    func allPlayableOfflineSongs() -> [Song] {
        (try? dbQueue.read { db in
            try Row.fetchAll(db, sql: """
                SELECT * FROM songs WHERE id IN (SELECT DISTINCT song_id FROM audio_cache)
                ORDER BY LOWER(title) ASC
                """).map(Self.song(from:))
        }) ?? []
    }

    func playlistIDs(containing songID: String) -> Set<String> {
        let rows = (try? dbQueue.read { db in
            try String.fetchAll(db, sql: "SELECT DISTINCT playlist_id FROM playlist_tracks WHERE song_id = ?", arguments: [songID])
        }) ?? []
        return Set(rows)
    }

    /// Returns starred or frequently-played local songs absent from `excluding` (e.g. recent listening history),
    /// powering offline-capable rediscovery ("尘封挚爱").
    func forgottenFavoriteCandidates(excluding recentIDs: Set<String>, limit: Int = 24) -> [Song] {
        let pool = (try? dbQueue.read { db in
            try Row.fetchAll(db, sql: """
                SELECT * FROM songs
                WHERE starred = 1 OR play_count >= 5
                ORDER BY starred DESC, play_count DESC, LOWER(title) ASC
                LIMIT ?
                """, arguments: [max(limit * 3, 60)]).map(Self.song(from:))
        }) ?? []
        var picked: [Song] = []
        picked.reserveCapacity(limit)
        for song in pool where !recentIDs.contains(song.id) {
            picked.append(song)
            if picked.count >= limit { break }
        }
        return picked
    }

    func favoriteSongs() -> [Song] {
        (try? dbQueue.read { db in
            try Row.fetchAll(db, sql: "SELECT * FROM songs WHERE starred = 1 ORDER BY play_count DESC, LOWER(title) ASC").map(Self.song(from:))
        }) ?? []
    }

    func topPlayedSongs(limit: Int = 20) -> [Song] {
        (try? dbQueue.read { db in
            try Row.fetchAll(
                db,
                sql: "SELECT * FROM songs ORDER BY play_count DESC, starred DESC, LOWER(title) ASC LIMIT ?",
                arguments: [limit]
            ).map(Self.song(from:))
        }) ?? []
    }

    func song(id: String) -> Song? {
        try? dbQueue.read { db in
            try Row.fetchOne(db, sql: "SELECT * FROM songs WHERE id = ?", arguments: [id]).map(Self.song(from:))
        }
    }

    func setStarred(songID: String, starred: Bool) {
        try? dbQueue.write { db in
            try db.execute(sql: "UPDATE songs SET starred = ? WHERE id = ?", arguments: [starred, songID])
        }
    }

    func setStarredAsync(songID: String, starred: Bool) {
        dbQueue.asyncWrite({ db in
            try db.execute(sql: "UPDATE songs SET starred = ? WHERE id = ?", arguments: [starred, songID])
        }, completion: { _, _ in })
    }

    func albums(orderByRecent: Bool = true) -> [Album] {
        let order = orderByRecent
            ? "COALESCE(played, '') DESC, play_count DESC, COALESCE(created, '') DESC, LOWER(name) ASC"
            : "COALESCE(created, '') DESC, LOWER(name) ASC"
        return (try? dbQueue.read { db in
            try Row.fetchAll(db, sql: "SELECT * FROM albums ORDER BY \(order)").map(Self.album(from:))
        }) ?? []
    }

    func album(id: String) -> Album? {
        try? dbQueue.read { db in
            try Row.fetchOne(db, sql: "SELECT * FROM albums WHERE id = ?", arguments: [id]).map(Self.album(from:))
        }
    }

    func songsInAlbum(_ albumID: String) -> [Song] {
        (try? dbQueue.read { db in
            try Row.fetchAll(db, sql: "SELECT * FROM songs WHERE album_id = ? ORDER BY COALESCE(track, 9999) ASC, LOWER(title) ASC",
                             arguments: [albumID]).map(Self.song(from:))
        }) ?? []
    }

    func artists() -> [Artist] {
        (try? dbQueue.read { db in
            try Row.fetchAll(db, sql: "SELECT * FROM artists ORDER BY LOWER(name) ASC").map(Self.artist(from:))
        }) ?? []
    }

    func artist(id: String) -> Artist? {
        try? dbQueue.read { db in
            try Row.fetchOne(db, sql: "SELECT * FROM artists WHERE id = ?", arguments: [id]).map(Self.artist(from:))
        }
    }

    func albumsByArtist(_ artistID: String) -> [Album] {
        (try? dbQueue.read { db in
            try Row.fetchAll(db, sql: "SELECT * FROM albums WHERE artist_id = ? ORDER BY COALESCE(year, 0) DESC, LOWER(name) ASC",
                             arguments: [artistID]).map(Self.album(from:))
        }) ?? []
    }

    func songsByArtist(_ artistID: String) -> [Song] {
        (try? dbQueue.read { db in
            try Row.fetchAll(db, sql: "SELECT * FROM songs WHERE artist_id = ? ORDER BY play_count DESC, LOWER(title) ASC",
                             arguments: [artistID]).map(Self.song(from:))
        }) ?? []
    }

    func playlists() -> [Playlist] {
        (try? dbQueue.read { db in
            try Row.fetchAll(db, sql: "SELECT * FROM playlists ORDER BY LOWER(name) ASC").map(Self.playlist(from:))
        }) ?? []
    }

    struct PlaylistTrackEntry: Equatable, Hashable, Sendable, Identifiable {
        let position: Int
        let song: Song
        var id: Int { position }
    }

    func playlistEntries(_ playlistID: String) -> [PlaylistTrackEntry] {
        (try? dbQueue.read { db in
            try Row.fetchAll(db, sql: """
                SELECT pt.position AS playlist_position, s.* FROM playlist_tracks pt
                JOIN songs s ON s.id = pt.song_id
                WHERE pt.playlist_id = ?
                ORDER BY pt.position ASC
            """, arguments: [playlistID]).map { row in
                PlaylistTrackEntry(position: row["playlist_position"], song: Self.song(from: row))
            }
        }) ?? []
    }

    func playlistEntriesAsync(_ playlistID: String) async -> [PlaylistTrackEntry] {
        (try? await dbQueue.read { db in
            try Row.fetchAll(db, sql: """
                SELECT pt.position AS playlist_position, s.* FROM playlist_tracks pt
                JOIN songs s ON s.id = pt.song_id
                WHERE pt.playlist_id = ?
                ORDER BY pt.position ASC
            """, arguments: [playlistID]).map { row in
                PlaylistTrackEntry(position: row["playlist_position"], song: Self.song(from: row))
            }
        }) ?? []
    }

    func songsInPlaylist(_ playlistID: String) -> [Song] {
        playlistEntries(playlistID).map(\.song)
    }

    // MARK: - Incremental Local Playlist Mutations (avoids full-catalog rebuilds on playlist CRUD)

    private static func fetchPlaylistsAndCovers(in db: Database) throws -> (playlists: [Playlist], covers: [String: String]) {
        let allPlaylists = try Row.fetchAll(db, sql: "SELECT * FROM playlists ORDER BY LOWER(name) ASC").map(Self.playlist(from:))
        var playlistCovers: [String: String] = [:]
        let coverRows = try Row.fetchAll(db, sql: """
            SELECT pt.playlist_id, COALESCE(NULLIF(s.cover_art, ''), s.id) AS cid
            FROM playlist_tracks pt
            JOIN songs s ON s.id = pt.song_id
            WHERE pt.position = (
                SELECT MIN(pt2.position) FROM playlist_tracks pt2 WHERE pt2.playlist_id = pt.playlist_id
            )
        """)
        for row in coverRows {
            if let pid: String = row["playlist_id"], let cid: String = row["cid"], !cid.isEmpty {
                playlistCovers[pid] = cid
            }
        }
        return (allPlaylists, playlistCovers)
    }

    func upsertPlaylistLocal(_ playlist: Playlist, songIDs: [String]?) -> (playlists: [Playlist], covers: [String: String])? {
        try? dbQueue.write { db in
            let effectiveCount = songIDs?.count ?? playlist.songCount
            try db.execute(
                sql: "INSERT OR REPLACE INTO playlists(id, name, comment, song_count, duration, cover_art) VALUES (?,?,?,?,?,?)",
                arguments: [playlist.id, playlist.name, playlist.comment, effectiveCount, playlist.duration, playlist.coverArt]
            )
            if let songIDs {
                try db.execute(sql: "DELETE FROM playlist_tracks WHERE playlist_id = ?", arguments: [playlist.id])
                let ptStmt = try db.makeStatement(sql: "INSERT OR REPLACE INTO playlist_tracks(playlist_id, position, song_id) VALUES (?,?,?)")
                for (pos, sid) in songIDs.enumerated() {
                    try ptStmt.execute(arguments: [playlist.id, pos, sid])
                }
            }
            return try Self.fetchPlaylistsAndCovers(in: db)
        }
    }

    func renamePlaylistLocal(id: String, name: String) -> (playlists: [Playlist], covers: [String: String])? {
        try? dbQueue.write { db in
            try db.execute(sql: "UPDATE playlists SET name = ? WHERE id = ?", arguments: [name, id])
            return try Self.fetchPlaylistsAndCovers(in: db)
        }
    }

    func deletePlaylistLocal(id: String) -> (playlists: [Playlist], covers: [String: String])? {
        try? dbQueue.write { db in
            try db.execute(sql: "DELETE FROM playlist_tracks WHERE playlist_id = ?", arguments: [id])
            try db.execute(sql: "DELETE FROM playlists WHERE id = ?", arguments: [id])
            return try Self.fetchPlaylistsAndCovers(in: db)
        }
    }

    func addPlaylistTracksLocal(playlistID: String, songIDs: [String]) -> (playlists: [Playlist], covers: [String: String])? {
        guard !songIDs.isEmpty else { return nil }
        return try? dbQueue.write { db in
            var existing = try String.fetchAll(
                db,
                sql: "SELECT song_id FROM playlist_tracks WHERE playlist_id = ? ORDER BY position ASC",
                arguments: [playlistID]
            )
            let have = Set(existing)
            var appended = false
            for sid in songIDs where !have.contains(sid) {
                existing.append(sid)
                appended = true
            }
            if appended {
                try db.execute(sql: "DELETE FROM playlist_tracks WHERE playlist_id = ?", arguments: [playlistID])
                let ptStmt = try db.makeStatement(sql: "INSERT OR REPLACE INTO playlist_tracks(playlist_id, position, song_id) VALUES (?,?,?)")
                for (pos, sid) in existing.enumerated() {
                    try ptStmt.execute(arguments: [playlistID, pos, sid])
                }
                try db.execute(sql: "UPDATE playlists SET song_count = ? WHERE id = ?", arguments: [existing.count, playlistID])
            }
            return try Self.fetchPlaylistsAndCovers(in: db)
        }
    }

    func removePlaylistTrackLocal(playlistID: String, index: Int) -> (playlists: [Playlist], covers: [String: String])? {
        try? dbQueue.write { db in
            var existing = try String.fetchAll(
                db,
                sql: "SELECT song_id FROM playlist_tracks WHERE playlist_id = ? ORDER BY position ASC",
                arguments: [playlistID]
            )
            guard existing.indices.contains(index) else {
                return try Self.fetchPlaylistsAndCovers(in: db)
            }
            existing.remove(at: index)
            try db.execute(sql: "DELETE FROM playlist_tracks WHERE playlist_id = ?", arguments: [playlistID])
            let ptStmt = try db.makeStatement(sql: "INSERT OR REPLACE INTO playlist_tracks(playlist_id, position, song_id) VALUES (?,?,?)")
            for (pos, sid) in existing.enumerated() {
                try ptStmt.execute(arguments: [playlistID, pos, sid])
            }
            try db.execute(sql: "UPDATE playlists SET song_count = ? WHERE id = ?", arguments: [existing.count, playlistID])
            return try Self.fetchPlaylistsAndCovers(in: db)
        }
    }

    func movePlaylistTrackLocal(playlistID: String, from: Int, to: Int) -> (playlists: [Playlist], covers: [String: String])? {
        try? dbQueue.write { db in
            let existing = try String.fetchAll(
                db,
                sql: "SELECT song_id FROM playlist_tracks WHERE playlist_id = ? ORDER BY position ASC",
                arguments: [playlistID]
            )
            guard let reordered = PlaylistOrdering.moving(existing, from: from, to: to) else {
                return try Self.fetchPlaylistsAndCovers(in: db)
            }
            try db.execute(sql: "DELETE FROM playlist_tracks WHERE playlist_id = ?", arguments: [playlistID])
            let ptStmt = try db.makeStatement(sql: "INSERT OR REPLACE INTO playlist_tracks(playlist_id, position, song_id) VALUES (?,?,?)")
            for (pos, sid) in reordered.enumerated() {
                try ptStmt.execute(arguments: [playlistID, pos, sid])
            }
            return try Self.fetchPlaylistsAndCovers(in: db)
        }
    }

    func searchLocalAsync(query: String, limit: Int = 40) async -> (songs: [Song], albums: [Album], artists: [Artist], playlists: [Playlist]) {
        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return ([], [], [], []) }
        let like = "%\(trimmed)%"
        let ftsTokens = trimmed.split(whereSeparator: \.isWhitespace).map { token -> String in
            let safe = token.replacingOccurrences(of: "\"", with: "")
            return "\"\(safe)\"*"
        }.joined(separator: " ")

        return (try? await dbQueue.read { db in
            var songs: [Song] = []
            if !ftsTokens.isEmpty {
                songs = (try? Row.fetchAll(db, sql: """
                    SELECT s.* FROM songs_fts f
                    JOIN songs s ON s.id = f.song_id
                    WHERE songs_fts MATCH ?
                    ORDER BY s.play_count DESC, LOWER(s.title) ASC
                    LIMIT ?
                """, arguments: [ftsTokens, limit]).map(Self.song(from:))) ?? []
            }
            if songs.count < 10 {
                let extra = try Row.fetchAll(db, sql: """
                    SELECT * FROM songs
                    WHERE title LIKE ? OR artist LIKE ? OR album LIKE ?
                    ORDER BY play_count DESC, LOWER(title) ASC
                    LIMIT ?
                """, arguments: [like, like, like, limit]).map(Self.song(from:))
                var seen = Set(songs.map(\.id))
                for s in extra where seen.insert(s.id).inserted { songs.append(s) }
            }
            let albums = try Row.fetchAll(db, sql: """
                SELECT * FROM albums WHERE name LIKE ? OR artist LIKE ?
                ORDER BY play_count DESC, LOWER(name) ASC LIMIT 16
            """, arguments: [like, like]).map(Self.album(from:))
            let artists = try Row.fetchAll(db, sql: """
                SELECT * FROM artists WHERE name LIKE ? ORDER BY COALESCE(album_count, 0) DESC, LOWER(name) ASC LIMIT 12
            """, arguments: [like]).map(Self.artist(from:))
            let playlists = try Row.fetchAll(db, sql: """
                SELECT * FROM playlists WHERE name LIKE ? ORDER BY LOWER(name) ASC LIMIT 10
            """, arguments: [like]).map(Self.playlist(from:))
            return (songs, albums, artists, playlists)
        }) ?? ([], [], [], [])
    }

    func searchLocal(query: String, limit: Int = 40) -> (songs: [Song], albums: [Album], artists: [Artist], playlists: [Playlist]) {
        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return ([], [], [], []) }
        let like = "%\(trimmed)%"
        let ftsTokens = trimmed.split(whereSeparator: \.isWhitespace).map { token -> String in
            let safe = token.replacingOccurrences(of: "\"", with: "")
            return "\"\(safe)\"*"
        }.joined(separator: " ")

        return (try? dbQueue.read { db in
            var songs: [Song] = []
            if !ftsTokens.isEmpty {
                songs = (try? Row.fetchAll(db, sql: """
                    SELECT s.* FROM songs_fts f
                    JOIN songs s ON s.id = f.song_id
                    WHERE songs_fts MATCH ?
                    ORDER BY s.play_count DESC, LOWER(s.title) ASC
                    LIMIT ?
                """, arguments: [ftsTokens, limit]).map(Self.song(from:))) ?? []
            }
            if songs.count < 10 {
                let extra = try Row.fetchAll(db, sql: """
                    SELECT * FROM songs
                    WHERE title LIKE ? OR artist LIKE ? OR album LIKE ?
                    ORDER BY play_count DESC, LOWER(title) ASC
                    LIMIT ?
                """, arguments: [like, like, like, limit]).map(Self.song(from:))
                var seen = Set(songs.map(\.id))
                for s in extra where seen.insert(s.id).inserted { songs.append(s) }
            }
            let albums = try Row.fetchAll(db, sql: """
                SELECT * FROM albums WHERE name LIKE ? OR artist LIKE ?
                ORDER BY play_count DESC, LOWER(name) ASC LIMIT 16
            """, arguments: [like, like]).map(Self.album(from:))
            let artists = try Row.fetchAll(db, sql: """
                SELECT * FROM artists WHERE name LIKE ? ORDER BY COALESCE(album_count, 0) DESC, LOWER(name) ASC LIMIT 12
            """, arguments: [like]).map(Self.artist(from:))
            let playlists = try Row.fetchAll(db, sql: """
                SELECT * FROM playlists WHERE name LIKE ? ORDER BY LOWER(name) ASC LIMIT 10
            """, arguments: [like]).map(Self.playlist(from:))
            return (songs, albums, artists, playlists)
        }) ?? ([], [], [], [])
    }

    // MARK: - Audio Cache Ledger, Outbox, Lyrics & Meta

    func audioCacheRecords(songID: String) -> [CachedAudioRecord] {
        (try? dbQueue.read { db in
            try Row.fetchAll(db, sql: "SELECT * FROM audio_cache WHERE song_id = ?", arguments: [songID]).compactMap(Self.cacheRecord(from:))
        }) ?? []
    }

    func allAudioCacheRecords() -> [CachedAudioRecord] {
        (try? dbQueue.read { db in
            try Row.fetchAll(db, sql: "SELECT * FROM audio_cache").compactMap(Self.cacheRecord(from:))
        }) ?? []
    }

    func allCachedSongIDs() -> Set<String> {
        let ids = (try? dbQueue.read { try String.fetchAll($0, sql: "SELECT DISTINCT song_id FROM audio_cache") }) ?? []
        return Set(ids)
    }

    func pinnedSongIDs() -> Set<String> {
        let ids = (try? dbQueue.read { try String.fetchAll($0, sql: "SELECT DISTINCT song_id FROM audio_cache WHERE tier = 'pinned'") }) ?? []
        return Set(ids)
    }

    func upsertAudioCache(_ record: CachedAudioRecord) throws {
        try dbQueue.write { db in
            try db.execute(
                sql: """
                    INSERT INTO audio_cache(song_id, variant, file_size, tier, file_name, bytes, accessed_at, created_at)
                    VALUES (?,?,?,?,?,?,?,?)
                    ON CONFLICT(song_id, variant) DO UPDATE SET
                        file_size = excluded.file_size,
                        tier = CASE WHEN audio_cache.tier = 'pinned' OR excluded.tier = 'pinned' THEN 'pinned' ELSE 'auto' END,
                        file_name = excluded.file_name,
                        bytes = excluded.bytes,
                        accessed_at = excluded.accessed_at
                """,
                arguments: [
                    record.songID, record.variant.rawValue, record.fileSize, record.tier.rawValue,
                    record.fileName, record.bytes, record.accessedAt.timeIntervalSince1970, record.createdAt.timeIntervalSince1970
                ]
            )
        }
    }

    func touchAudioCache(songID: String, variant: StreamVariant) {
        try? dbQueue.write { db in
            try db.execute(
                sql: "UPDATE audio_cache SET accessed_at = ? WHERE song_id = ? AND variant = ?",
                arguments: [Date().timeIntervalSince1970, songID, variant.rawValue]
            )
        }
    }

    func touchAudioCacheAsync(songID: String, variant: StreamVariant) {
        let now = Date().timeIntervalSince1970
        dbQueue.asyncWrite({ db in
            try db.execute(
                sql: "UPDATE audio_cache SET accessed_at = ? WHERE song_id = ? AND variant = ?",
                arguments: [now, songID, variant.rawValue]
            )
        }, completion: { _, _ in })
    }

    func setAudioCacheTier(songID: String, tier: AudioCacheTier) {
        try? dbQueue.write { db in
            try db.execute(sql: "UPDATE audio_cache SET tier = ? WHERE song_id = ?", arguments: [tier.rawValue, songID])
        }
    }

    func deleteAudioCache(songID: String, variant: StreamVariant) {
        try? dbQueue.write { db in
            try db.execute(sql: "DELETE FROM audio_cache WHERE song_id = ? AND variant = ?", arguments: [songID, variant.rawValue])
        }
    }

    func evictableAutoCache() -> [CachedAudioRecord] {
        (try? dbQueue.read { db in
            try Row.fetchAll(db, sql: "SELECT * FROM audio_cache WHERE tier = 'auto' ORDER BY accessed_at ASC").compactMap(Self.cacheRecord(from:))
        }) ?? []
    }

    func storageSummary() -> StorageSummary {
        (try? dbQueue.read { db in
            let pinned = try Row.fetchOne(db, sql: "SELECT COALESCE(SUM(bytes), 0) AS b, COUNT(*) AS c FROM audio_cache WHERE tier = 'pinned'")
            let auto = try Row.fetchOne(db, sql: "SELECT COALESCE(SUM(bytes), 0) AS b, COUNT(*) AS c FROM audio_cache WHERE tier = 'auto'")
            return StorageSummary(
                pinnedBytes: pinned?["b"] ?? 0, pinnedCount: pinned?["c"] ?? 0,
                autoBytes: auto?["b"] ?? 0, autoCount: auto?["c"] ?? 0
            )
        }) ?? StorageSummary(pinnedBytes: 0, pinnedCount: 0, autoBytes: 0, autoCount: 0)
    }

    func enqueueScrobble(_ item: ScrobbleOutboxItem) {
        guard let data = try? JSONEncoder().encode(item) else { return }
        try? dbQueue.write { db in
            try db.execute(
                sql: "INSERT OR REPLACE INTO scrobble_outbox(id, payload, created_at) VALUES (?,?,?)",
                arguments: [item.id, data, Date().timeIntervalSince1970]
            )
        }
    }

    func pendingScrobbles(limit: Int = 50) -> [ScrobbleOutboxItem] {
        (try? dbQueue.read { db in
            let rows = try Row.fetchAll(db, sql: "SELECT payload FROM scrobble_outbox ORDER BY created_at ASC LIMIT ?", arguments: [limit])
            return rows.compactMap { row -> ScrobbleOutboxItem? in
                guard let data: Data = row["payload"] else { return nil }
                return try? JSONDecoder().decode(ScrobbleOutboxItem.self, from: data)
            }
        }) ?? []
    }

    func removeScrobble(id: String) {
        try? dbQueue.write { db in
            try db.execute(sql: "DELETE FROM scrobble_outbox WHERE id = ?", arguments: [id])
        }
    }

    func cachedLyrics(songID: String) -> LyricsDocument? {
        try? dbQueue.read { db in
            guard let data: Data = try Data.fetchOne(db, sql: "SELECT payload FROM lyrics_cache WHERE song_id = ?", arguments: [songID]) else { return nil }
            return try? JSONDecoder().decode(LyricsDocument.self, from: data)
        }
    }

    func saveLyrics(_ doc: LyricsDocument, for songID: String) {
        guard let data = try? JSONEncoder().encode(doc) else { return }
        try? dbQueue.write { db in
            try db.execute(
                sql: "INSERT OR REPLACE INTO lyrics_cache(song_id, payload, updated_at) VALUES (?,?,?)",
                arguments: [songID, data, Date().timeIntervalSince1970]
            )
        }
    }

    func meta(_ key: String) -> String? {
        try? dbQueue.read { try String.fetchOne($0, sql: "SELECT value FROM kv_meta WHERE key = ?", arguments: [key]) }
    }

    func setMeta(_ key: String, value: String) {
        try? dbQueue.write { db in
            try db.execute(sql: "INSERT OR REPLACE INTO kv_meta(key, value) VALUES (?, ?)", arguments: [key, value])
        }
    }

    private static func song(from row: Row) -> Song {
        Song(
            id: row["id"], title: row["title"], artist: row["artist"], album: row["album"],
            duration: row["duration"], suffix: row["suffix"], bitRate: row["bit_rate"], coverArt: row["cover_art"],
            artistId: row["artist_id"], albumId: row["album_id"], track: row["track"], year: row["year"],
            starred: row["starred"], size: row["size"], playCount: row["play_count"], created: row["created"],
            trackGain: row["track_gain"], trackPeak: row["track_peak"],
            albumGain: row["album_gain"], albumPeak: row["album_peak"],
            bpm: row["bpm"], energy: row["energy"], calm: row["calm"]
        )
    }

    private static func album(from row: Row) -> Album {
        Album(
            id: row["id"], name: row["name"], artist: row["artist"], artistId: row["artist_id"],
            year: row["year"], songCount: row["song_count"], duration: row["duration"], coverArt: row["cover_art"],
            starred: row["starred"], playCount: row["play_count"], played: row["played"], created: row["created"]
        )
    }

    private static func artist(from row: Row) -> Artist {
        Artist(id: row["id"], name: row["name"], albumCount: row["album_count"], coverArt: row["cover_art"], starred: row["starred"])
    }

    private static func playlist(from row: Row) -> Playlist {
        Playlist(id: row["id"], name: row["name"], songCount: row["song_count"], duration: row["duration"], coverArt: row["cover_art"], comment: row["comment"])
    }

    private static func cacheRecord(from row: Row) -> CachedAudioRecord? {
        guard let vRaw: String = row["variant"], let variant = StreamVariant(rawValue: vRaw),
              let tRaw: String = row["tier"], let tier = AudioCacheTier(rawValue: tRaw) else { return nil }
        return CachedAudioRecord(
            songID: row["song_id"], fileSize: row["file_size"], variant: variant, tier: tier,
            fileName: row["file_name"], bytes: row["bytes"],
            accessedAt: Date(timeIntervalSince1970: row["accessed_at"]),
            createdAt: Date(timeIntervalSince1970: row["created_at"])
        )
    }

    /// Wipes all user-scoped tables on explicit sign-out so switching accounts never leaks prior user data.
    func clearAllUserData() {
        try? dbQueue.write { db in
            for table in [
                "songs", "songs_fts", "albums", "artists", "playlists", "playlist_tracks",
                "audio_cache", "scrobble_outbox", "lyrics_cache", "kv_meta"
            ] {
                try db.execute(sql: "DELETE FROM \(table)")
            }
        }
    }
}
