import AVFoundation
import Foundation
import XCTest
@testable import Yinqi

final class Wave11FeedbackTests: XCTestCase {
    override func tearDown() {
        Wave11URLProtocolStub.reset()
        super.tearDown()
    }

    // MARK: - 1. Song Recommendation Fields & PlaySource Attribution

    func testSongRecommendationDecodingAndPlaySourceSemantics() throws {
        // Server recommendation with recSurface="pick" maps effectivePlaySource to "nijika"
        let pickJSON = Data("""
        {
          "id": "s-pick",
          "title": "夜に駆ける",
          "artist": "YOASOBI",
          "album": "THE BOOK",
          "recBatch": "batch-pick-01",
          "recSurface": "pick",
          "reasonTag": "深夜疾走",
          "by": "nijika"
        }
        """.utf8)
        let pickSong = try JSONDecoder().decode(Song.self, from: pickJSON)
        XCTAssertEqual(pickSong.recBatch, "batch-pick-01")
        XCTAssertEqual(pickSong.recSurface, "pick")
        XCTAssertEqual(pickSong.reasonTag, "深夜疾走")
        XCTAssertEqual(pickSong.effectivePlaySource, "nijika")
        XCTAssertEqual(pickSong.effectiveQueuedBy, "nijika")

        // withPlaySource must NOT overwrite server recSurface
        let dailySong = Song(
            id: "s-daily",
            title: "花鳥風月",
            artist: "SEKAI NO OWARI",
            album: "ENTERTAINMENT",
            recBatch: "batch-daily-01",
            recSurface: "foryou_daily"
        )
        let taggedDaily = dailySong.withPlaySource("library")
        XCTAssertNil(taggedDaily.playSource)
        XCTAssertEqual(taggedDaily.effectivePlaySource, "foryou_daily")
        XCTAssertEqual(taggedDaily.effectiveQueuedBy, "user")

        // Regular library song accepts playSource & queuedBy; existing playSource is preserved
        let plain = Song(id: "s-lib", title: "白春夢", artist: "ヨルシカ", album: "盗作")
        XCTAssertEqual(plain.effectivePlaySource, "")
        XCTAssertEqual(plain.effectiveQueuedBy, "user")
        let fromSearch = plain.withPlaySource("search")
        XCTAssertEqual(fromSearch.effectivePlaySource, "search")
        let retagged = fromSearch.withPlaySource("library", queuedBy: "nijika")
        XCTAssertEqual(retagged.effectivePlaySource, "search")
        XCTAssertEqual(retagged.effectiveQueuedBy, "nijika")

        // Legacy cached song without any Wave 11 fields decodes cleanly
        let legacyJSON = Data("""
        {"id":"legacy-1","title":"Old","artist":"A","album":"Al"}
        """.utf8)
        let legacy = try JSONDecoder().decode(Song.self, from: legacyJSON)
        XCTAssertNil(legacy.recBatch)
        XCTAssertNil(legacy.recSurface)
        XCTAssertNil(legacy.playSource)
        XCTAssertNil(legacy.reasonTag)
        XCTAssertNil(legacy.queuedBy)
        XCTAssertEqual(legacy.effectivePlaySource, "")
        XCTAssertEqual(legacy.effectiveQueuedBy, "user")
    }

    // MARK: - 2. ScrobbleOutboxItem Legacy Decoding & /api/music/plays Payload

    func testScrobbleOutboxLegacyCompatibilityAndRecordPlayPayload() async throws {
        // Legacy SQLite outbox JSON missing queuedBy / startedBy / playSource / recBatch / playRecorded / endedMS
        let legacyRow = Data("""
        {
          "id": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
          "song": {"id":"s-1","title":"Song","artist":"Art","album":"Alb","recBatch":"b-legacy","recSurface":"pick"},
          "duration": 210,
          "listened": 180,
          "position": 205,
          "reason": "ended",
          "resumed": false,
          "startedMS": 1700000000000,
          "shouldScrobbleLibrary": true
        }
        """.utf8)
        let decoded = try JSONDecoder().decode(ScrobbleOutboxItem.self, from: legacyRow)
        XCTAssertEqual(decoded.queuedBy, "user")
        XCTAssertEqual(decoded.startedBy, "user")
        XCTAssertNil(decoded.playSource)
        XCTAssertNil(decoded.recBatch)
        XCTAssertFalse(decoded.playRecorded)

        // Real MusicHTTP.recordPlay sends queued_by / started_by / play_source / rec_batch with <= 64 truncation
        let longBatch = String(repeating: "x", count: 80)
        let song = Song(
            id: "s-auto",
            title: "ギターと孤独と蒼い惑星",
            artist: "結束バンド",
            album: "結束バンド",
            recBatch: longBatch,
            recSurface: "foryou_fresh",
            queuedBy: "nijika"
        )
        let item = ScrobbleOutboxItem(
            id: "11111111-2222-4333-8444-555555555555",
            song: song,
            duration: 229,
            listened: 220,
            position: 228,
            reason: "ended",
            resumed: false,
            startedMS: 1_700_000_000_000,
            endedMS: 1_700_000_220_000,
            shouldScrobbleLibrary: true,
            queuedBy: "nijika",
            startedBy: "auto",
            playSource: "foryou_fresh",
            recBatch: longBatch
        )

        var capturedPlays: [[String: Any]] = []
        Wave11URLProtocolStub.handler = { req in
            let body = try Wave11URLProtocolStub.bodyData(from: req)
            let obj = try XCTUnwrap(JSONSerialization.jsonObject(with: body) as? [String: Any])
            capturedPlays.append(obj)
            return (200, Data(#"{"ok":true,"recorded":true,"outcome":"finished"}"#.utf8))
        }

        let client = makeStubClient()
        try await client.recordPlay(item, token: "tok")
        try await client.recordPlay(decoded, token: "tok")

        // Unknown play_source is sanitized to empty string
        let badSourceItem = ScrobbleOutboxItem(
            id: "22222222-2222-4333-8444-555555555555",
            song: Song(id: "s-bad", title: "B", artist: "A", album: ""),
            duration: 100, listened: 60, position: 60, reason: "changed", resumed: false,
            startedMS: 1_700_000_000_000, shouldScrobbleLibrary: false,
            queuedBy: "user", startedBy: "user", playSource: "unknown_surface", recBatch: nil
        )
        try await client.recordPlay(badSourceItem, token: "tok")

        XCTAssertEqual(capturedPlays.count, 3)
        XCTAssertEqual(capturedPlays[0]["queued_by"] as? String, "nijika")
        XCTAssertEqual(capturedPlays[0]["started_by"] as? String, "auto")
        XCTAssertEqual(capturedPlays[0]["play_source"] as? String, "foryou_fresh")
        let sentBatch = try XCTUnwrap(capturedPlays[0]["rec_batch"] as? String)
        XCTAssertEqual(sentBatch.count, 64)
        XCTAssertEqual(sentBatch, String(repeating: "x", count: 64))

        // Legacy item falls back to song.effectivePlaySource ("pick" -> "nijika") & song.recBatch
        XCTAssertEqual(capturedPlays[1]["queued_by"] as? String, "user")
        XCTAssertEqual(capturedPlays[1]["started_by"] as? String, "user")
        XCTAssertEqual(capturedPlays[1]["play_source"] as? String, "nijika")
        XCTAssertEqual(capturedPlays[1]["rec_batch"] as? String, "b-legacy")

        // Invalid play_source is dropped to ""
        XCTAssertEqual(capturedPlays[2]["play_source"] as? String, "")
        XCTAssertEqual(capturedPlays[2]["rec_batch"] as? String, "")
    }

    // MARK: - 3. MusicMoment Coding & /api/music/moment API

    func testMusicMomentModelsAndHTTPRequests() async throws {
        var requests: [(method: String, path: String, body: [String: Any]?)] = []
        Wave11URLProtocolStub.handler = { req in
            let method = req.httpMethod ?? "GET"
            let path = req.url?.path ?? ""
            var jsonBody: [String: Any]? = nil
            if let raw = try? Wave11URLProtocolStub.bodyData(from: req), !raw.isEmpty {
                jsonBody = try? JSONSerialization.jsonObject(with: raw) as? [String: Any]
            }
            requests.append((method, path, jsonBody))
            if method == "GET" && path == "/api/music/moment" {
                let data = Data("""
                {"moments":[
                  {"song_id":"s1","kind":"cool","title":"Song 1","artist":"Artist 1","remaining":0.95,"created_at":"2026-12-06T00:00:00+00:00"},
                  {"song_id":"s2","kind":"more","title":"Song 2","artist":"Artist 2","remaining":0.80,"created_at":"2026-12-06T01:00:00+00:00"}
                ]}
                """.utf8)
                return (200, data)
            }
            if method == "POST" && path == "/api/music/moment" {
                let kind = jsonBody?["kind"] as? String ?? "off"
                let momentsJSON = kind == "off" ? "[]" :
                    #"[{"song_id":"s1","kind":"\#(kind)","title":"Song 1","artist":"Artist 1","remaining":1.0}]"#
                return (200, Data(#"{"ok":true,"kind":"\#(kind)","moments":\#(momentsJSON)}"#.utf8))
            }
            return (404, Data())
        }

        let client = makeStubClient()
        let fetched = try await client.musicMoments(token: "tok")
        XCTAssertEqual(fetched.moments.count, 2)
        XCTAssertEqual(fetched.moments[0].songId, "s1")
        XCTAssertEqual(fetched.moments[0].kind, .cool)
        XCTAssertEqual(fetched.moments[0].remaining, 0.95, accuracy: 0.001)
        XCTAssertEqual(fetched.moments[1].kind, .more)

        let song = Song(id: "s1", title: "Song 1", artist: "Artist 1", album: "Alb")
        let setMore = try await client.setMusicMoment(song: song, kind: .more, token: "tok")
        XCTAssertEqual(setMore.ok, true)
        XCTAssertEqual(setMore.kind, .more)
        XCTAssertEqual(setMore.moments.first?.songId, "s1")

        let setOff = try await client.setMusicMoment(song: song, kind: .off, token: "tok")
        XCTAssertEqual(setOff.kind, .off)
        XCTAssertTrue(setOff.moments.isEmpty)

        XCTAssertEqual(requests.count, 3)
        XCTAssertEqual(requests[0].method, "GET")
        XCTAssertEqual(requests[0].path, "/api/music/moment")
        XCTAssertEqual(requests[1].method, "POST")
        XCTAssertEqual(requests[1].body?["song_id"] as? String, "s1")
        XCTAssertEqual(requests[1].body?["title"] as? String, "Song 1")
        XCTAssertEqual(requests[1].body?["artist"] as? String, "Artist 1")
        XCTAssertEqual(requests[1].body?["kind"] as? String, "more")
        XCTAssertEqual(requests[2].body?["kind"] as? String, "off")
    }

    @MainActor
    func testStoreSetSongMomentUpdatesStateWithUndoWithoutTouchingFavorite() throws {
        let db = try LibraryDatabase()
        let song = Song(id: "s-fav", title: "白春夢", artist: "ヨルシカ", album: "盗作", starred: true)
        try db.replaceCatalog(CatalogSnapshot(version: "v1", songs: [song], albums: [], artists: [], playlists: []))
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        store.isDemoMode = true

        XCTAssertTrue(store.isStarred(song))
        XCTAssertNil(store.momentKind(for: song))

        store.setSongMoment(song, kind: .cool)
        XCTAssertEqual(store.momentKind(for: song), .cool)
        XCTAssertTrue(store.isStarred(song), "短期听感绝不可修改红心收藏")
        XCTAssertEqual(store.toast?.undoTitle, "撤销")

        // Invoke undo action -> restores previous nil state
        store.toast?.undoAction?()
        XCTAssertNil(store.momentKind(for: song))
        XCTAssertTrue(store.isStarred(song))

        // Switch from .more -> .cool -> undo returns to .more
        store.setSongMoment(song, kind: .more)
        XCTAssertEqual(store.momentKind(for: song), .more)
        store.setSongMoment(song, kind: .cool)
        XCTAssertEqual(store.momentKind(for: song), .cool)
        store.toast?.undoAction?()
        XCTAssertEqual(store.momentKind(for: song), .more)
    }

    // MARK: - 4. Recommendation Presented Dedupe, Cap (50), Filtering & Rollback

    @MainActor
    func testReportRecPresentedDedupeBatchCapFilteringAndRollback() async throws {
        let db = try LibraryDatabase()
        let store = YinqiStore(database: db, enableNetworkMonitor: false)

        // 1) Songs without recBatch are filtered out; duplicates are deduped
        let noBatch = Song(id: "plain-1", title: "Plain", artist: "A", album: "")
        let recA = Song(id: "r1", title: "Rec 1", artist: "A", album: "", recBatch: "b-1", recSurface: "foryou_fresh")
        let recB = Song(id: "r2", title: "Rec 2", artist: "A", album: "", recBatch: "b-1", recSurface: "foryou_fresh")

        var sentBatches: [[RecPresentedItem]] = []
        let marked1 = await store.sendRecPresented([noBatch, recA, recA, recB]) { items in
            sentBatches.append(items)
            return RecPresentedResponse(ok: true, marked: items.count)
        }
        XCTAssertEqual(marked1, 2)
        XCTAssertEqual(sentBatches.count, 1)
        XCTAssertEqual(sentBatches[0], [
            RecPresentedItem(batch: "b-1", songId: "r1"),
            RecPresentedItem(batch: "b-1", songId: "r2")
        ])

        // 2) Repeating the same songs sends nothing (idempotent)
        let markedRepeat = await store.sendRecPresented([recA, recB]) { items in
            sentBatches.append(items)
            return RecPresentedResponse(ok: true, marked: items.count)
        }
        XCTAssertEqual(markedRepeat, 0)
        XCTAssertEqual(sentBatches.count, 1)

        // 3) Failure rolls back dedupe keys so retry sends again
        let recFail = Song(id: "r-fail", title: "Fail", artist: "A", album: "", recBatch: "b-2")
        let failedMarked = await store.sendRecPresented([recFail]) { _ in
            throw MusicHTTPError.status(503)
        }
        XCTAssertEqual(failedMarked, 0)
        XCTAssertFalse(store.reportedPresentedRecKeys.contains("b-2:r-fail"))

        let retryMarked = await store.sendRecPresented([recFail]) { items in
            sentBatches.append(items)
            return RecPresentedResponse(ok: true, marked: items.count)
        }
        XCTAssertEqual(retryMarked, 1)
        XCTAssertTrue(store.reportedPresentedRecKeys.contains("b-2:r-fail"))

        // 4) Batch cap of 50 items per request
        let sixtyFive = (0..<65).map { idx in
            Song(id: "cap-\(idx)", title: "T\(idx)", artist: "A", album: "", recBatch: "b-cap")
        }
        let firstCap = await store.sendRecPresented(sixtyFive) { items in
            sentBatches.append(items)
            return RecPresentedResponse(ok: true, marked: items.count)
        }
        XCTAssertEqual(firstCap, 50)
        XCTAssertEqual(sentBatches.last?.count, 50)

        let secondCap = await store.sendRecPresented(sixtyFive) { items in
            sentBatches.append(items)
            return RecPresentedResponse(ok: true, marked: items.count)
        }
        XCTAssertEqual(secondCap, 15)
        XCTAssertEqual(sentBatches.last?.count, 15)

        // 5) Silent Handoff restore (play: false) must NOT mark presented
        let silentRec = Song(id: "silent-1", title: "Silent", artist: "A", album: "", recBatch: "b-silent", recSurface: "radio")
        store.player.restoreFromHandoff(
            HandoffPayload(device: "Mac", song: silentRec, queue: [silentRec], queueIndex: 0, position: 10, duration: 200, status: "paused", repeat: "off", updatedAt: nil),
            play: false
        )
        XCTAssertFalse(store.player.wantsPlayback)
        XCTAssertFalse(store.reportedPresentedRecKeys.contains("b-silent:silent-1"))
    }

    func testMusicHTTPReportRecPresentedPayloadAndCap() async throws {
        var capturedBody: [String: Any]?
        Wave11URLProtocolStub.handler = { req in
            XCTAssertEqual(req.httpMethod, "POST")
            XCTAssertEqual(req.url?.path, "/api/music/recs/presented")
            let raw = try Wave11URLProtocolStub.bodyData(from: req)
            capturedBody = try JSONSerialization.jsonObject(with: raw) as? [String: Any]
            let count = (capturedBody?["items"] as? [[String: Any]])?.count ?? 0
            return (200, Data(#"{"ok":true,"marked":\#(count)}"#.utf8))
        }

        let client = makeStubClient()
        let items = (0..<60).map { RecPresentedItem(batch: "b-http", songId: "s-\($0)") }
        let res = try await client.reportRecPresented(items: items, token: "tok")
        XCTAssertEqual(res.ok, true)
        XCTAssertEqual(res.marked, 50)
        let sentItems = try XCTUnwrap(capturedBody?["items"] as? [[String: Any]])
        XCTAssertEqual(sentItems.count, 50)
        XCTAssertEqual(sentItems.first?["batch"] as? String, "b-http")
        XCTAssertEqual(sentItems.first?["song_id"] as? String, "s-0")
    }

    // MARK: - 5. MusicPlayer Auto-Advance ("auto") vs Manual Skip ("user") & Remove Current Emit

    @MainActor
    func testPlayerStartedByAutoVsUserAndRemoveCurrentEmitsSession() async throws {
        let directory = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let wavURL = directory.appending(component: "two-seconds.wav")
        try writeSilentWAV(to: wavURL, seconds: 2)

        let defaults = try XCTUnwrap(UserDefaults(suiteName: "Wave11Player.\(UUID())"))
        defer { defaults.removeObject(forKey: "playback.queue") }

        let player = MusicPlayer(
            storage: PlaybackStorage(defaults: defaults),
            log: ProbeLog(directory: directory),
            integrateWithSystem: false,
            initialSignedIn: true,
            resolve: { _, _ in
                StreamTarget(url: wavURL, source: .local, variant: .original, profile: .ios, resolutionMS: 1)
            },
            cover: { _ in nil },
            onUnauthorized: {}
        )
        player.autoMixEnabled = false

        var emitted: [ScrobbleOutboxItem] = []
        player.onTrackSessionEnded = { item in
            emitted.append(item)
        }

        let s1 = Song(id: "t1", title: "Track 1", artist: "A", album: "Al", duration: 2, suffix: "wav",
                      recBatch: "b-daily", recSurface: "foryou_daily")
        let s2 = Song(id: "t2", title: "Track 2", artist: "A", album: "Al", duration: 2, suffix: "wav",
                      recBatch: "b-auto", recSurface: "pick", queuedBy: "nijika")
        let s3 = Song(id: "t3", title: "Track 3", artist: "A", album: "Al", duration: 2, suffix: "wav")
        let s4 = Song(id: "t4", title: "Track 4", artist: "A", album: "Al", duration: 2, suffix: "wav")

        // Track 1 started by user -> plays naturally to end (~2s) -> auto-advances to Track 2
        player.replaceQueue([s1, s2, s3, s4], at: 0, playSource: "library")
        try await waitUntil(timeoutSeconds: 6) {
            emitted.count >= 1 && player.current?.id == "t2" && player.hasStarted
        }
        XCTAssertEqual(emitted[0].song.id, "t1")
        XCTAssertEqual(emitted[0].reason, "ended")
        XCTAssertEqual(emitted[0].startedBy, "user")
        XCTAssertEqual(emitted[0].queuedBy, "user")
        XCTAssertEqual(emitted[0].playSource, "foryou_daily")
        XCTAssertEqual(emitted[0].recBatch, "b-daily")

        // Track 2 started by auto-advance -> listen > 1.6s then manually skip via next()
        try await Task.sleep(for: .milliseconds(1750))
        player.next()
        try await waitUntil(timeoutSeconds: 5) {
            emitted.count >= 2 && player.current?.id == "t3" && player.hasStarted
        }
        XCTAssertEqual(emitted[1].song.id, "t2")
        XCTAssertEqual(emitted[1].reason, "changed")
        XCTAssertEqual(emitted[1].startedBy, "auto")
        XCTAssertEqual(emitted[1].queuedBy, "nijika")
        XCTAssertEqual(emitted[1].playSource, "nijika")
        XCTAssertEqual(emitted[1].recBatch, "b-auto")

        // Track 3 started by user next() -> listen > 1.6s then remove current queue item -> must emit "changed"
        try await Task.sleep(for: .milliseconds(1750))
        player.removeQueueItem(at: player.queue.index)
        try await waitUntil(timeoutSeconds: 5) { emitted.count >= 3 }
        XCTAssertEqual(emitted[2].song.id, "t3")
        XCTAssertEqual(emitted[2].reason, "changed")
        XCTAssertEqual(emitted[2].startedBy, "user")
        XCTAssertEqual(emitted[2].playSource, "library")
        XCTAssertEqual(player.current?.id, "t4")

        player.pause()
    }

    // MARK: - Helpers

    private func makeStubClient() -> MusicHTTP {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.protocolClasses = [Wave11URLProtocolStub.self]
        return MusicHTTP(configuration: cfg)
    }

    @MainActor
    private func waitUntil(timeoutSeconds: Double = 5, _ condition: () -> Bool) async throws {
        let deadline = ContinuousClock.now + .seconds(timeoutSeconds)
        while !condition() && ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(25))
        }
        XCTAssertTrue(condition(), "Timed out waiting for playback condition")
    }

    private func writeSilentWAV(to url: URL, seconds: Int) throws {
        let sampleRate: UInt32 = 8000
        let dataSize = UInt32(seconds) * sampleRate * 2
        var header = Data()
        func append<T: FixedWidthInteger>(_ value: T) {
            withUnsafeBytes(of: value.littleEndian) { header.append(contentsOf: $0) }
        }
        header.append(contentsOf: Array("RIFF".utf8)); append(36 + dataSize)
        header.append(contentsOf: Array("WAVEfmt ".utf8)); append(UInt32(16)); append(UInt16(1)); append(UInt16(1))
        append(sampleRate); append(sampleRate * 2); append(UInt16(2)); append(UInt16(16))
        header.append(contentsOf: Array("data".utf8)); append(dataSize)
        try (header + Data(count: Int(dataSize))).write(to: url)
    }
}

private final class Wave11URLProtocolStub: URLProtocol, @unchecked Sendable {
    private static let lock = NSLock()
    private static var _handler: ((URLRequest) throws -> (Int, Data))?

    static var handler: ((URLRequest) throws -> (Int, Data))? {
        get { lock.withLock { _handler } }
        set { lock.withLock { _handler = newValue } }
    }

    static func reset() {
        handler = nil
    }

    static func bodyData(from request: URLRequest) throws -> Data {
        if let body = request.httpBody { return body }
        guard let stream = request.httpBodyStream else { return Data() }
        stream.open()
        defer { stream.close() }
        var data = Data()
        let bufferSize = 4096
        let buffer = UnsafeMutablePointer<UInt8>.allocate(capacity: bufferSize)
        defer { buffer.deallocate() }
        while stream.hasBytesAvailable {
            let read = stream.read(buffer, maxLength: bufferSize)
            if read > 0 {
                data.append(buffer, count: read)
            } else {
                break
            }
        }
        return data
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url else { return }
        do {
            let (status, body) = try Self.handler?(request) ?? (404, Data())
            let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1",
                                           headerFields: ["Content-Type": "application/json"])!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: body)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}
}
