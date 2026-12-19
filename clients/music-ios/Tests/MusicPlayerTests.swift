import AVFoundation
import Foundation
import Network
import XCTest
@testable import Yinqi

final class MusicPlayerTests: XCTestCase {
    @MainActor
    func testRestoreIsSilentAndTemporaryQueueDoesNotOverwriteSavedPosition() throws {
        let defaults = try XCTUnwrap(UserDefaults(suiteName: "YinqiTests.\(UUID())"))
        defer { defaults.removeObject(forKey: "playback.queue") }
        let storage = PlaybackStorage(defaults: defaults)
        let original = QueueSnapshot(songs: [testSong("one"), testSong("two")], index: 1, position: 12.75)
        storage.save(original)
        let directory = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        let player = MusicPlayer(storage: storage, log: ProbeLog(directory: directory), integrateWithSystem: false,
                                 resolve: { _, _ in throw MusicHTTPError.invalidResponse }, cover: { _ in nil },
                                 onUnauthorized: {})
        XCTAssertEqual(player.snapshot, original)
        XCTAssertFalse(player.wantsPlayback)
        XCTAssertNil(player.loadTask)
        player.beginTemporaryQueue()
        player.replaceQueue([testSong("sample")], at: 0)
        XCTAssertEqual(storage.load(), original)
        player.restoreQueue(original, play: false)
        XCTAssertEqual(player.snapshot, original)
        XCTAssertNil(player.loadTask)
    }

    @MainActor
    func testAnOldResolutionCompletingAfterRapidSkipCannotReplaceNewItem() async throws {
        let defaults = try XCTUnwrap(UserDefaults(suiteName: "YinqiTests.\(UUID())"))
        defer { defaults.removeObject(forKey: "playback.queue") }
        let directory = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }

        let older = directory.appending(component: "older.wav")
        let newer = directory.appending(component: "newer.wav")
        try writeSilentWAV(to: older)
        try writeSilentWAV(to: newer)
        let (starts, observed) = AsyncStream<String>.makeStream()
        var start = starts.makeAsyncIterator()
        var resolutions: [String: CheckedContinuation<StreamTarget, Never>] = [:]
        let player = MusicPlayer(storage: PlaybackStorage(defaults: defaults), log: ProbeLog(directory: directory),
                                 integrateWithSystem: false, resolve: { song, _ in
            // Intentionally ignore task cancellation to simulate an out-of-order resolver.
            await withCheckedContinuation { continuation in
                resolutions[song.id] = continuation
                observed.yield(song.id)
            }
        }, cover: { _ in nil }, onUnauthorized: {})

        player.replaceQueue([testSong("older"), testSong("newer")], at: 0)
        let oldTask = try XCTUnwrap(player.loadTask)
        let first = await start.next()
        XCTAssertEqual(first, "older")
        player.next()
        let newTask = try XCTUnwrap(player.loadTask)
        let second = await start.next()
        XCTAssertEqual(second, "newer")
        player.pause()
        resolutions.removeValue(forKey: "newer")?.resume(returning: target(newer))
        await newTask.value
        XCTAssertEqual(player.current?.id, "newer")
        XCTAssertEqual(player.target?.url, newer)
        resolutions.removeValue(forKey: "older")?.resume(returning: target(older))
        await oldTask.value
        XCTAssertEqual(player.current?.id, "newer")
        XCTAssertEqual(player.target?.url, newer)
        observed.finish()
    }

    private func target(_ url: URL) -> StreamTarget {
        StreamTarget(url: url, source: .direct, variant: .original, profile: .ios, resolutionMS: 1)
    }

    @MainActor
    func testOnlyLatestSeekCompletesAndLogsElapsedTimeAndPosition() async throws {
        let defaults = try XCTUnwrap(UserDefaults(suiteName: "YinqiTests.\(UUID())"))
        defer { defaults.removeObject(forKey: "playback.queue") }
        let directory = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let url = directory.appending(component: "sample.wav")
        try writeSilentWAV(to: url)
        let stream = target(url)
        let player = MusicPlayer(storage: PlaybackStorage(defaults: defaults), log: ProbeLog(directory: directory),
                                 integrateWithSystem: false, resolve: { _, _ in stream },
                                 cover: { _ in nil }, onUnauthorized: {})
        player.replaceQueue([testSong("sample", suffix: "wav")], at: 0)
        player.pause()
        let readyDeadline = ContinuousClock.now + .seconds(5)
        while player.isLoading && ContinuousClock.now < readyDeadline {
            try await Task.sleep(for: .milliseconds(10))
        }
        XCTAssertFalse(player.isLoading)
        XCTAssertNil(player.failure)
        XCTAssertNotNil(player.playerDuration)

        player.seek(to: 0.25)
        player.seek(to: 0.75)
        XCTAssertTrue(player.isSeeking)
        XCTAssertEqual(player.position, 0.75, accuracy: 0.001)

        let logFile = directory.appending(component: "probe.jsonl")
        let logDeadline = ContinuousClock.now + .seconds(5)
        var completions: [SeekLogEntry] = []
        repeat {
            let lines = (try? String(contentsOf: logFile, encoding: .utf8))?.split(separator: "\n") ?? []
            completions = lines.compactMap { try? JSONDecoder().decode(SeekLogEntry.self, from: Data($0.utf8)) }
                .filter { $0.event == .seekDone }
            if !completions.isEmpty { break }
            try await Task.sleep(for: .milliseconds(10))
        } while ContinuousClock.now < logDeadline

        XCTAssertEqual(completions.count, 1)
        XCTAssertFalse(player.isSeeking)
        let completion = try XCTUnwrap(completions.first)
        let seek = try XCTUnwrap(player.lastSeek)
        XCTAssertEqual(completion.position, 0.75, accuracy: 0.02)
        XCTAssertEqual(completion.position, seek.position)
        XCTAssertEqual(completion.seekMS, seek.milliseconds)
        XCTAssertGreaterThanOrEqual(seek.milliseconds, 0)
    }

    private struct SeekLogEntry: Decodable {
        let event: ProbeEvent
        let position: Double
        let seekMS: Int?
    }
}

final class MusicPlayerRecoveryTests: XCTestCase {
    @MainActor
    func testOldItemCallbacksAreDiscardedAfterReplacingPlayer() async throws {
        let fixture = try PlaybackFixture()
        defer { fixture.cleanUp() }
        let player = fixture.makePlayer()
        player.replaceQueue([testSong("first"), testSong("second", suffix: "wav")], at: 0)
        player.pause()
        await player.loadTask?.value
        let oldPlayer = player.avPlayer
        let oldItem = try XCTUnwrap(oldPlayer.currentItem)

        // Queue the callback on the main actor, then leave the precise-timing item before it runs.
        NotificationCenter.default.post(name: .AVPlayerItemDidPlayToEndTime, object: oldItem)
        player.next()
        player.pause()
        await player.loadTask?.value

        XCTAssertTrue(player.avPlayer !== oldPlayer)
        XCTAssertNil(oldPlayer.currentItem)
        XCTAssertNotNil(player.avPlayer.currentItem)
        XCTAssertEqual(player.current?.id, "second")
        XCTAssertNil(player.lastFinish)
    }

    #if os(iOS)
    @MainActor
    func testResetNotificationAndItemErrorReloadOnceAtSavedPosition() async throws {
        try await assertSingleReload(errorFirst: false)
        try await assertSingleReload(errorFirst: true)
    }

    @MainActor
    private func assertSingleReload(errorFirst: Bool) async throws {
        let fixture = try PlaybackFixture()
        defer { fixture.cleanUp() }
        let player = fixture.makePlayer(integrateWithSystem: true)
        let saved = QueueSnapshot(songs: [testSong("sample", suffix: "wav")], index: 0, position: 0.4)
        player.restoreQueue(saved, play: true)
        player.pause()
        await player.loadTask?.value
        let oldPlayer = player.avPlayer
        let oldItem = try XCTUnwrap(oldPlayer.currentItem)

        if errorFirst {
            postResetError(for: oldItem)
        } else {
            postResetNotification()
            postResetError(for: oldItem)
        }
        try await waitUntil { player.avPlayer !== oldPlayer }
        let replacement = player.avPlayer
        if errorFirst { postResetNotification() }
        await player.loadTask?.value
        try await waitUntil { !player.isLoading }

        XCTAssertTrue(player.avPlayer === replacement)
        XCTAssertEqual(fixture.resolutions, 2)
        XCTAssertEqual(player.current?.id, "sample")
        XCTAssertNotNil(player.avPlayer.currentItem)
        XCTAssertEqual(player.position, 0.4, accuracy: 0.02)
        XCTAssertFalse(player.wantsPlayback)
        XCTAssertNil(player.failure)
        let logFile = fixture.directory.appending(component: "probe.jsonl")
        try await waitUntil {
            (try? String(contentsOf: logFile, encoding: .utf8))?.contains(#""event":"mediaReset""#) == true
        }
        let log = try String(contentsOf: logFile, encoding: .utf8)
        XCTAssertEqual(log.components(separatedBy: #""event":"mediaReset""#).count, 2)
    }

    @MainActor
    func testSecondFailureStopsAndPlayResolvesAgain() async throws {
        let fixture = try PlaybackFixture()
        defer { fixture.cleanUp() }
        let player = fixture.makePlayer()
        player.replaceQueue([testSong("sample", suffix: "wav")], at: 0)
        player.pause()
        await player.loadTask?.value
        let first = try XCTUnwrap(player.avPlayer.currentItem)
        postResetError(for: first)
        try await waitUntil { fixture.resolutions == 2 && player.avPlayer.currentItem != nil }
        let retryPlayer = player.avPlayer
        let retry = try XCTUnwrap(retryPlayer.currentItem)
        postResetError(for: retry)
        try await waitUntil { player.failure != nil }

        XCTAssertEqual(player.failure, ProbeError(resetError))
        XCTAssertTrue(player.avPlayer !== retryPlayer)
        XCTAssertNil(player.avPlayer.currentItem)
        XCTAssertFalse(player.wantsPlayback)
        XCTAssertFalse(player.isLoading)
        XCTAssertEqual(fixture.resolutions, 2)

        player.play()
        XCTAssertTrue(player.wantsPlayback)
        await player.loadTask?.value
        try await waitUntil { player.hasStarted }
        player.pause()
        XCTAssertNotNil(player.avPlayer.currentItem)
        XCTAssertNil(player.failure)
        XCTAssertEqual(fixture.resolutions, 3)
    }
    #endif

    @MainActor
    func testAutoSkipsBrokenOnlineTrackAndStopsAfterMaxConsecutiveSkips() async throws {
        let fixture = try PlaybackFixture()
        defer { fixture.cleanUp() }
        var skippedIDs: [String] = []
        let player = MusicPlayer(
            storage: PlaybackStorage(defaults: fixture.defaults),
            log: ProbeLog(directory: fixture.directory),
            integrateWithSystem: false,
            resolve: { song, _ in
                if song.id.hasPrefix("bad") {
                    throw MusicHTTPError.status(422)
                }
                return StreamTarget(
                    url: fixture.directory.appending(component: "sample.wav"),
                    source: .direct, variant: .original, profile: .ios, resolutionMS: 1
                )
            },
            cover: { _ in nil },
            onUnauthorized: {}
        )
        player.updateNetwork(.wifi)
        player.onTrackSkippedOnFailure = { skippedIDs.append($0.id) }

        // 1) Broken first track auto-skips to playable second track
        player.replaceQueue([testSong("bad-1"), testSong("good-2", suffix: "wav")], at: 0)
        try await waitUntil { player.current?.id == "good-2" && player.hasStarted }
        XCTAssertEqual(skippedIDs, ["bad-1"])
        XCTAssertNil(player.failure)

        // 2) Four broken tracks in a row auto-skip at most 3 times and then halt cleanly
        skippedIDs = []
        player.replaceQueue([testSong("bad-a"), testSong("bad-b"), testSong("bad-c"), testSong("bad-d")], at: 0)
        try await waitUntil { player.failure != nil }
        XCTAssertEqual(skippedIDs, ["bad-a", "bad-b", "bad-c"])
        XCTAssertEqual(player.current?.id, "bad-d")
        XCTAssertFalse(player.wantsPlayback)

        // 3) Offline failure never blind-skips to the next track
        skippedIDs = []
        player.updateNetwork(.offline)
        player.replaceQueue([testSong("bad-off-1"), testSong("good-off-2", suffix: "wav")], at: 0)
        try await waitUntil { player.failure != nil }
        XCTAssertTrue(skippedIDs.isEmpty)
        XCTAssertEqual(player.current?.id, "bad-off-1")
    }

    #if os(iOS)
    private var resetError: NSError {
        NSError(domain: AVFoundationErrorDomain, code: AVError.Code.mediaServicesWereReset.rawValue)
    }

    private func postResetError(for item: AVPlayerItem) {
        NotificationCenter.default.post(name: .AVPlayerItemFailedToPlayToEndTime, object: item,
                                        userInfo: [AVPlayerItemFailedToPlayToEndTimeErrorKey: resetError])
    }

    private func postResetNotification() {
        NotificationCenter.default.post(name: AVAudioSession.mediaServicesWereResetNotification, object: nil)
    }
    #endif

    @MainActor
    private func waitUntil(_ condition: () -> Bool) async throws {
        let deadline = ContinuousClock.now + .seconds(5)
        while !condition() && ContinuousClock.now < deadline {
            try await Task.sleep(for: .milliseconds(10))
        }
        XCTAssertTrue(condition(), "Playback state did not change before the deadline")
    }

    private final class PlaybackFixture {
        let directory = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        let defaults: UserDefaults
        var resolutions = 0

        init() throws {
            defaults = try XCTUnwrap(UserDefaults(suiteName: "YinqiTests.\(UUID())"))
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            try writeSilentWAV(to: directory.appending(component: "sample.wav"))
        }

        @MainActor
        func makePlayer(integrateWithSystem: Bool = false) -> Yinqi.MusicPlayer {
            let player = MusicPlayer(storage: PlaybackStorage(defaults: defaults), log: ProbeLog(directory: directory),
                                     integrateWithSystem: integrateWithSystem, resolve: { [self] _, _ in
                resolutions += 1
                return StreamTarget(url: directory.appending(component: "sample.wav"), source: .direct,
                                    variant: .original, profile: .ios, resolutionMS: 1)
            }, cover: { _ in nil }, onUnauthorized: {})
            player.prepareRestoredQueue()
            return player
        }

        func cleanUp() {
            defaults.removeObject(forKey: "playback.queue")
            try? FileManager.default.removeItem(at: directory)
        }
    }

    @MainActor
    func testRadioReplacementPreservesQueueOnceAndRestoreConsumes() {
        let defaults = try! XCTUnwrap(UserDefaults(suiteName: "YinqiTests.\(UUID())"))
        defer { defaults.removeObject(forKey: "playback.queue") }
        let directory = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        let player = MusicPlayer(storage: PlaybackStorage(defaults: defaults), log: ProbeLog(directory: directory),
                                 integrateWithSystem: false, resolve: { _, _ in throw MusicHTTPError.invalidResponse },
                                 cover: { _ in nil }, onUnauthorized: {})

        let album = QueueSnapshot(songs: [testSong("a1"), testSong("a2"), testSong("a3")], index: 1, position: 42.5)
        player.restoreQueue(album, play: false)
        XCTAssertNil(player.preservedQueueSnapshot)

        // 进入电台：保留专辑队列与位置。
        player.replaceQueue([testSong("r1"), testSong("r2")], at: 0, radioStationID: "personal", radioTitle: "私人电台")
        let preserved = try! XCTUnwrap(player.preservedQueueSnapshot)
        XCTAssertEqual(preserved.snapshot.songs.map(\.id), ["a1", "a2", "a3"])
        XCTAssertEqual(preserved.snapshot.index, 1)
        XCTAssertEqual(preserved.snapshot.position, 42.5)
        XCTAssertFalse(preserved.wasPlaying)

        // 电台之间切换不覆盖最初那份。
        player.replaceQueue([testSong("r9")], at: 0, radioStationID: "theme", radioTitle: "深夜静听")
        XCTAssertEqual(player.preservedQueueSnapshot?.snapshot.songs.map(\.id), ["a1", "a2", "a3"])

        // 主动恢复：带回歌曲、位置，且按暂停态恢复不抢播；快照被消费。
        player.restorePreservedQueue()
        XCTAssertNil(player.preservedQueueSnapshot)
        XCTAssertEqual(player.snapshot.songs.map(\.id), ["a1", "a2", "a3"])
        XCTAssertEqual(player.snapshot.index, 1)
        XCTAssertEqual(player.position, 42.5, accuracy: 0.01)
        XCTAssertFalse(player.wantsPlayback)
        XCTAssertNil(player.loadTask)
    }

    @MainActor
    func testManualNonRadioPlaybackInvalidatesPreservedSnapshot() {
        let defaults = try! XCTUnwrap(UserDefaults(suiteName: "YinqiTests.\(UUID())"))
        defer { defaults.removeObject(forKey: "playback.queue") }
        let directory = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        let player = MusicPlayer(storage: PlaybackStorage(defaults: defaults), log: ProbeLog(directory: directory),
                                 integrateWithSystem: false, resolve: { _, _ in throw MusicHTTPError.invalidResponse },
                                 cover: { _ in nil }, onUnauthorized: {})
        player.restoreQueue(QueueSnapshot(songs: [testSong("a1")], index: 0, position: 5), play: false)
        player.replaceQueue([testSong("r1")], at: 0, radioStationID: "personal", radioTitle: "私人电台")
        XCTAssertNotNil(player.preservedQueueSnapshot)

        // 用户在电台上又主动点了专辑：之前那份快照过期，不能留着误导恢复。
        player.replaceQueue([testSong("b1")], at: 0)
        XCTAssertNil(player.preservedQueueSnapshot)
    }

    @MainActor
    func testSleepTimerStateTransitionsAreExclusiveAndClearable() {
        let defaults = try! XCTUnwrap(UserDefaults(suiteName: "YinqiTests.\(UUID())"))
        defer { defaults.removeObject(forKey: "playback.queue") }
        let directory = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        let player = MusicPlayer(storage: PlaybackStorage(defaults: defaults), log: ProbeLog(directory: directory),
                                 integrateWithSystem: false, resolve: { _, _ in throw MusicHTTPError.invalidResponse },
                                 cover: { _ in nil }, onUnauthorized: {})
        player.setSleepTimer(minutes: 30)
        let until = try! XCTUnwrap(player.sleepUntil)
        XCTAssertEqual(until.timeIntervalSinceNow, 1800, accuracy: 5)
        XCTAssertFalse(player.sleepAfterCurrentTrack)

        player.setSleepAfterCurrentTrack()
        XCTAssertNil(player.sleepUntil)
        XCTAssertTrue(player.sleepAfterCurrentTrack)

        player.setSleepTimer(minutes: 15)
        XCTAssertNotNil(player.sleepUntil)
        XCTAssertFalse(player.sleepAfterCurrentTrack, "定时和本曲结束互斥，不能同时生效")

        player.clearSleepTimer()
        XCTAssertNil(player.sleepUntil)
        XCTAssertFalse(player.sleepAfterCurrentTrack)

        player.setSleepTimer(minutes: nil)
        XCTAssertNil(player.sleepUntil)
    }

    @MainActor
    func testCoverCacheBridgePrefersHigherResAndPreventsTrackSwitchBlackFlash() async throws {
        CoverCacheBridge.shared.clear()
        let thumb = PlatformGraphics.renderImage(size: CGSize(width: 140, height: 140)) { ctx in
            ctx.setFillColor(red: 0.7, green: 0.3, blue: 0.2, alpha: 1)
            ctx.fill(CGRect(x: 0, y: 0, width: 140, height: 140))
        }
        let hiRes = PlatformGraphics.renderImage(size: CGSize(width: 640, height: 640)) { ctx in
            ctx.setFillColor(red: 0.2, green: 0.4, blue: 0.8, alpha: 1)
            ctx.fill(CGRect(x: 0, y: 0, width: 640, height: 640))
        }

        // Smaller image must never downgrade a cached high-res cover.
        CoverCacheBridge.shared.store(hiRes, for: "cov-hi")
        CoverCacheBridge.shared.store(thumb, for: "cov-hi")
        let storedHi = try XCTUnwrap(CoverCacheBridge.shared.image(for: "cov-hi"))
        XCTAssertTrue(CoverCacheBridge.isHighResolution(storedHi))

        // Low-res thumbnail populates immediately, then upgrades asynchronously to 640px without flashing nil.
        CoverCacheBridge.shared.store(thumb, for: "cov-1")
        let defaults = try XCTUnwrap(UserDefaults(suiteName: "YinqiTests.\(UUID())"))
        defer { defaults.removeObject(forKey: "playback.queue") }
        let directory = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        let upgraded = expectation(description: "thumbnail upgrades to high-res")
        let player = MusicPlayer(
            storage: PlaybackStorage(defaults: defaults),
            log: ProbeLog(directory: directory),
            integrateWithSystem: false,
            resolve: { _, _ in throw MusicHTTPError.invalidResponse },
            cover: { id in
                if id == "cov-1" {
                    try? await Task.sleep(for: .milliseconds(30))
                    upgraded.fulfill()
                    return hiRes
                }
                try? await Task.sleep(for: .milliseconds(80))
                return nil
            },
            onUnauthorized: {}
        )
        player.cachedCoverSync = { CoverCacheBridge.shared.image(for: $0) }

        let s1 = Song(id: "s1", title: "S1", artist: "A", album: "Al", coverArt: "cov-1")
        let s2 = Song(id: "s2", title: "S2", artist: "A", album: "Al", coverArt: "cov-uncached")
        player.restoreQueue(QueueSnapshot(songs: [s1, s2], index: 0, position: 0), play: false)
        // Synchronous thumbnail hit avoids flash-to-placeholder on track switch.
        XCTAssertNotNil(player.artwork)
        XCTAssertNotNil(player.backdropArtwork)
        XCTAssertFalse(CoverCacheBridge.isHighResolution(try XCTUnwrap(player.artwork)))

        await fulfillment(of: [upgraded], timeout: 2.0)
        try? await Task.sleep(for: .milliseconds(60))
        XCTAssertTrue(CoverCacheBridge.isHighResolution(try XCTUnwrap(player.artwork)))

        // Switching to a song with an uncached cover retains `backdropArtwork` while fetching (zero gray flash).
        player.next()
        XCTAssertNil(player.artwork)
        XCTAssertNotNil(player.backdropArtwork)
    }

    @MainActor
    func testCanRestartCurrentTrackMirrorsHalfSecondThreshold() {
        let defaults = try! XCTUnwrap(UserDefaults(suiteName: "YinqiTests.\(UUID())"))
        defer { defaults.removeObject(forKey: "playback.queue") }
        let directory = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        let player = MusicPlayer(
            storage: PlaybackStorage(defaults: defaults),
            log: ProbeLog(directory: directory),
            integrateWithSystem: false,
            resolve: { _, _ in throw MusicHTTPError.invalidResponse },
            cover: { _ in nil },
            onUnauthorized: {}
        )
        player.restoreQueue(QueueSnapshot(songs: [testSong("t1")], index: 0, position: 0.2), play: false)
        XCTAssertFalse(player.canRestartCurrentTrack)
        player.seek(to: 1.5)
        XCTAssertTrue(player.canRestartCurrentTrack)
        player.seek(to: 0.1)
        XCTAssertFalse(player.canRestartCurrentTrack)
    }

    func testAmbientBackdropRendererProducesPrebaked192TextureAndCachesIt() throws {
        let source = PlatformGraphics.renderImage(size: CGSize(width: 512, height: 512)) { ctx in
            ctx.setFillColor(red: 0.3, green: 0.5, blue: 0.7, alpha: 1)
            ctx.fill(CGRect(x: 0, y: 0, width: 512, height: 512))
        }
        let cg = try XCTUnwrap(source.cgImageCompat)
        let rendered = try XCTUnwrap(AmbientBackdropRenderer.render(cg, cacheKey: 99123))
        XCTAssertEqual(rendered.width, 192)
        XCTAssertEqual(rendered.height, 192)
        let cached = try XCTUnwrap(AmbientBackdropRenderer.render(cg, cacheKey: 99123))
        XCTAssertTrue(rendered === cached)
    }

    func testLibraryDatabaseDiskUsesWALPoolAndCreatesPerfIndexes() throws {
        let dir = FileManager.default.temporaryDirectory.appending(component: "YinqiWAL-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }
        let dbPath = dir.appending(component: "yinqi.sqlite").path
        let db = try LibraryDatabase(path: dbPath)
        let journalMode = try db.dbQueue.read { try String.fetchOne($0, sql: "PRAGMA journal_mode") }
        XCTAssertEqual(journalMode?.lowercased(), "wal")
        let indexes = try db.dbQueue.read {
            try String.fetchAll($0, sql: "SELECT name FROM sqlite_master WHERE type = 'index' AND name LIKE 'idx_%'")
        }
        XCTAssertTrue(Set(indexes).isSuperset(of: [
            "idx_songs_album_id",
            "idx_songs_artist_id",
            "idx_songs_starred_play_count",
            "idx_albums_artist_id",
            "idx_playlist_tracks_song_id",
            "idx_audio_cache_tier_accessed"
        ]))
    }

    func testLoudnessNormalizerHeadroomBoostsQuietTracksAndRespectsAlbumGain() throws {
        // ReplayGain 2.0 (-18 LUFS ref) is aligned to unified -14 LUFS (+4 dB offset, capped at 0 dB / 1.0 linear).
        let quietTrack = Song(
            id: "q1", title: "Quiet", artist: "A", album: "Al",
            trackGain: 2.0, trackPeak: 0.45, albumGain: -6.0, albumPeak: 0.70
        )
        let normal14LUFSTrack = Song(
            id: "n1", title: "Normal14", artist: "A", album: "Al",
            trackGain: -4.0, trackPeak: 0.95
        )
        let loudTrack = Song(
            id: "l1", title: "Loud", artist: "A", album: "Al",
            trackGain: -10.0, trackPeak: 1.0, albumGain: -8.0, albumPeak: 1.0
        )
        let quietLinear = try XCTUnwrap(LoudnessNormalizer.linearGain(song: quietTrack, preferAlbumGain: false))
        let normalLinear = try XCTUnwrap(LoudnessNormalizer.linearGain(song: normal14LUFSTrack, preferAlbumGain: false))
        let loudLinear = try XCTUnwrap(LoudnessNormalizer.linearGain(song: loudTrack, preferAlbumGain: false))

        // -14 LUFS track plays at full 1.0 (no 4-12 dB attenuation loss); -8 LUFS loud track trims by -6 dB (~0.501).
        XCTAssertEqual(quietLinear, 1.0, accuracy: 0.01)
        XCTAssertEqual(normalLinear, 1.0, accuracy: 0.01)
        XCTAssertEqual(loudLinear, Float(pow(10.0, -6.0 / 20.0)), accuracy: 0.01)
        XCTAssertGreaterThan(quietLinear, loudLinear * 1.9)

        // Sequential album playback selects albumGain (-6 + 4 = -2 dB) over trackGain (+2 dB) to preserve dynamics.
        let albumContextQuiet = try XCTUnwrap(LoudnessNormalizer.linearGain(song: quietTrack, preferAlbumGain: true))
        XCTAssertEqual(albumContextQuiet, Float(pow(10.0, -2.0 / 20.0)), accuracy: 0.01)

        // True-peak ceiling prevents digital clipping when peak > 1.0.
        let hotPeakTrack = Song(id: "p1", title: "Hot", artist: "A", album: "Al", trackGain: 4.0, trackPeak: 1.4)
        let peakLimited = try XCTUnwrap(LoudnessNormalizer.linearGain(song: hotPeakTrack, preferAlbumGain: false))
        XCTAssertLessThanOrEqual(peakLimited, Float(1.0 / 1.4) + 0.001)

        // Analyzed LUFS path matches ReplayGain path identically for the same integrated loudness (-8 LUFS).
        let analyzedIntel = AudioTrackIntelligence(
            songID: "a1", integratedLUFS: -8.0, peakDB: -1.0, bpm: nil, beatSeconds: [], outroStartSeconds: nil
        )
        let analyzedLinear = try XCTUnwrap(analyzedIntel.normalizationGain)
        XCTAssertEqual(analyzedLinear, loudLinear, accuracy: 0.005)

        // Untagged online track receives protective -3.5 dB trim instead of raw 0 dB (prevents 8-12 dB ear blasts).
        let onlineUntagged = Song(id: "online:netease:12345", title: "Online Pop", artist: "A", album: "Al")
        let onlineLinear = try XCTUnwrap(LoudnessNormalizer.linearGain(song: onlineUntagged, preferAlbumGain: false))
        XCTAssertEqual(onlineLinear, Float(pow(10.0, LoudnessNormalizer.untaggedOnlineFallbackDB / 20.0)), accuracy: 0.01)
        let dbGap = abs(20.0 * log10(Double(onlineLinear)) - 20.0 * log10(Double(loudLinear)))
        XCTAssertLessThanOrEqual(dbGap, 3.0, "Online untagged track must stay close to library ReplayGain target")
    }

    @MainActor
    func testSequentialAlbumPairAndEqualPowerCrossfadeCurves() {
        let t1 = Song(id: "a1", title: "T1", artist: "A", album: "Live", albumId: "alb-1", track: 1)
        let t2 = Song(id: "a2", title: "T2", artist: "A", album: "Live", albumId: "alb-1", track: 2)
        let t4 = Song(id: "a4", title: "T4", artist: "A", album: "Live", albumId: "alb-1", track: 4)
        let other = Song(id: "b1", title: "B1", artist: "B", album: "Other", albumId: "alb-2", track: 1)

        XCTAssertTrue(MusicPlayer.isSequentialAlbumPair(current: t1, next: t2, shuffleEnabled: false))
        XCTAssertFalse(MusicPlayer.isSequentialAlbumPair(current: t1, next: t2, shuffleEnabled: true))
        XCTAssertFalse(MusicPlayer.isSequentialAlbumPair(current: t1, next: t4, shuffleEnabled: false))
        XCTAssertFalse(MusicPlayer.isSequentialAlbumPair(current: t1, next: other, shuffleEnabled: false))

        for p in stride(from: 0.0, through: 1.0, by: 0.1) {
            let g = MusicPlayer.equalPowerGains(progress: p)
            let power = Double(g.outgoing * g.outgoing + g.incoming * g.incoming)
            XCTAssertEqual(power, 1.0, accuracy: 0.001)
        }
    }

    func testIndexedMP4FlacDisablesPreciseTimingPenalty() {
        let flacSong = Song(id: "f1", title: "Flac", artist: "A", album: "Al", suffix: "flac")
        let rawTarget = StreamTarget(
            url: URL(string: "https://hakoniwa.example.com/api/music/stream/f1")!,
            source: .hakoniwa, variant: .original, profile: .ios, resolutionMS: 20, isMP4Indexed: false
        )
        let indexedTarget = StreamTarget(
            url: URL(string: "https://hakoniwa.example.com/api/music/stream/f1")!,
            source: .hakoniwa, variant: .original, profile: .ios, resolutionMS: 20, isMP4Indexed: true, mimeType: "audio/mp4"
        )
        XCTAssertEqual(rawTarget.assetOptions(for: flacSong)[AVURLAssetPreferPreciseDurationAndTimingKey] as? Bool, true)
        XCTAssertNil(indexedTarget.assetOptions(for: flacSong)[AVURLAssetPreferPreciseDurationAndTimingKey])
    }

    func testStreamByteRangeTrackerAndHTTPRequestParser() {
        var tracker = StreamByteRangeTracker()
        tracker.insert(100..<200)
        tracker.insert(0..<100)
        XCTAssertEqual(tracker.ranges, [0..<200])
        XCTAssertFalse(tracker.isComplete(totalLength: 250))
        tracker.insert(180..<250)
        XCTAssertTrue(tracker.isComplete(totalLength: 250))
        XCTAssertTrue(tracker.contains(50..<220))

        let req = LocalProxyHTTPRequest.parse("GET /s/abc.m4a HTTP/1.1\r\nHost: 127.0.0.1\r\nRange: bytes=1024-4095")
        XCTAssertEqual(req?.method, "GET")
        XCTAssertEqual(req?.path, "/s/abc.m4a")
        XCTAssertEqual(req?.rangeStart, 1024)
        XCTAssertEqual(req?.rangeEnd, 4095)

        let cr = LocalProxyHTTPRequest.parseContentRange("bytes 0-99/1000")
        XCTAssertEqual(cr?.start, 0)
        XCTAssertEqual(cr?.end, 99)
        XCTAssertEqual(cr?.total, 1000)
    }

    func testServerBPMAndAudioFeaturesPersistThroughSQLiteV3() throws {
        let db = try LibraryDatabase()
        let song = Song(
            id: "af1", title: "Tempo", artist: "A", album: "Al",
            trackGain: -3.2, trackPeak: 0.92, albumGain: -2.8, albumPeak: 0.95,
            bpm: 128.0, energy: 82, calm: 18
        )
        try db.replaceCatalog(CatalogSnapshot(version: "v1", songs: [song], albums: [], artists: [], playlists: []))
        let loaded = try XCTUnwrap(db.song(id: "af1"))
        XCTAssertEqual(loaded.albumGain ?? 0, -2.8, accuracy: 0.001)
        XCTAssertEqual(loaded.albumPeak ?? 0, 0.95, accuracy: 0.001)
        XCTAssertEqual(loaded.bpm ?? 0, 128.0, accuracy: 0.001)
        XCTAssertEqual(loaded.energy, 82)
        XCTAssertEqual(loaded.calm, 18)

        let intel = try XCTUnwrap(AudioTrackIntelligence.fromServerFeatures(song: loaded))
        XCTAssertEqual(intel.bpm ?? 0, 128.0, accuracy: 0.01)
        XCTAssertGreaterThan(intel.beatPulse(at: 0.02), 0.5)
    }

    func testLocalAudioCacheProxyStreamsCachesAndServesFromDisk() async throws {
        // Spin up a minimal local upstream loopback server returning synthetic audio payload bytes.
        let payload = Data((0..<8192).map { UInt8($0 & 0xFF) })
        let dir = FileManager.default.temporaryDirectory.appending(component: "YinqiProxyTest-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }

        let upstreamQueue = DispatchQueue(label: "test.upstream.audio")
        let params = NWParameters.tcp
        params.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: .any)
        let upstreamListener = try NWListener(using: params)
        let upstreamCountLock = NSLock()
        var upstreamRequestCount = 0

        let listenerReady = expectation(description: "upstream listener ready")
        upstreamListener.stateUpdateHandler = { state in
            if case .ready = state { listenerReady.fulfill() }
        }
        upstreamListener.newConnectionHandler = { conn in
            conn.start(queue: upstreamQueue)
            conn.receive(minimumIncompleteLength: 1, maximumLength: 8192) { data, _, _, _ in
                upstreamCountLock.lock()
                upstreamRequestCount += 1
                upstreamCountLock.unlock()
                let headerText = data.flatMap { String(data: $0, encoding: .utf8) } ?? ""
                let parsed = LocalProxyHTTPRequest.parse(headerText)
                let start = Int(parsed?.rangeStart ?? 0)
                let end = min(payload.count - 1, Int(parsed?.rangeEnd ?? Int64(payload.count - 1)))
                let slice = payload[start...end]
                let statusLine = parsed?.hasRange == true ? "HTTP/1.1 206 Partial Content" : "HTTP/1.1 200 OK"
                var resp = "\(statusLine)\r\nContent-Type: audio/mp4\r\nContent-Length: \(slice.count)\r\nAccept-Ranges: bytes\r\n"
                if parsed?.hasRange == true {
                    resp += "Content-Range: bytes \(start)-\(end)/\(payload.count)\r\n"
                }
                resp += "Connection: close\r\n\r\n"
                var wire = Data(resp.utf8)
                wire.append(slice)
                conn.send(content: wire, isComplete: true, completion: .contentProcessed { _ in conn.cancel() })
            }
        }
        upstreamListener.start(queue: upstreamQueue)
        defer { upstreamListener.cancel() }
        await fulfillment(of: [listenerReady], timeout: 3.0)
        let upstreamPort = try XCTUnwrap(upstreamListener.port?.rawValue)

        let proxy = LocalAudioCacheProxy(partsDirectory: dir)
        proxy.startIfNeeded()
        defer { proxy.stop() }
        for _ in 0..<40 where proxy.listeningPort == 0 {
            try? await Task.sleep(for: .milliseconds(25))
        }
        XCTAssertGreaterThan(proxy.listeningPort, 0)

        let committed = expectation(description: "proxy commits completed stream to cache")
        var committedBytes = 0
        let song = Song(id: "p-test-1", title: "ProxyTest", artist: "A", album: "Al", suffix: "m4a")
        let upstreamTarget = StreamTarget(
            url: URL(string: "http://127.0.0.1:\(upstreamPort)/audio.m4a")!,
            source: .direct, variant: .apple, profile: .ios, resolutionMS: 5, isMP4Indexed: true, mimeType: "audio/mp4"
        )
        let proxied = try XCTUnwrap(proxy.proxyTarget(for: song, upstream: upstreamTarget) { partURL, _, _, _ in
            committedBytes = (try? Data(contentsOf: partURL).count) ?? 0
            try? FileManager.default.removeItem(at: partURL)
            committed.fulfill()
        })

        // 1st request: streams through proxy from upstream & caches on the fly.
        let (firstData, firstResp) = try await URLSession.shared.data(from: proxied.url)
        XCTAssertEqual((firstResp as? HTTPURLResponse)?.statusCode, 200)
        XCTAssertEqual(firstData, payload)
        await fulfillment(of: [committed], timeout: 3.0)
        XCTAssertEqual(committedBytes, payload.count)
        XCTAssertTrue(proxy.isStreamingThroughProxy(songID: song.id))

        upstreamCountLock.lock()
        let hitsAfterFirst = upstreamRequestCount
        upstreamCountLock.unlock()
        XCTAssertEqual(hitsAfterFirst, 1)

        // 2nd request (Range replay / seek): served directly from local disk with ZERO upstream network hits!
        var rangeReq = URLRequest(url: proxied.url)
        rangeReq.setValue("bytes=1024-2047", forHTTPHeaderField: "Range")
        let (secondData, secondResp) = try await URLSession.shared.data(for: rangeReq)
        XCTAssertEqual((secondResp as? HTTPURLResponse)?.statusCode, 206)
        XCTAssertEqual(secondData, payload[1024...2047])

        upstreamCountLock.lock()
        let hitsAfterSecond = upstreamRequestCount
        upstreamCountLock.unlock()
        XCTAssertEqual(hitsAfterSecond, 1, "Second Range read should hit local proxy disk cache without re-fetching upstream")
    }

    func testJapaneseFuriganaRubyParsingPreservesCleanTextAndSegments() throws {
        let parsed1 = LyricModel.parseRuby("明日(あした)へ届(とど)く光《ひかり》")
        XCTAssertEqual(parsed1.plain, "明日へ届く光")
        XCTAssertEqual(parsed1.segments.count, 5)
        XCTAssertEqual(parsed1.segments[0], LyricRubySegment(base: "明日", ruby: "あした"))
        XCTAssertEqual(parsed1.segments[1], LyricRubySegment(base: "へ", ruby: nil))
        XCTAssertEqual(parsed1.segments[2], LyricRubySegment(base: "届", ruby: "とど"))
        XCTAssertEqual(parsed1.segments[3], LyricRubySegment(base: "く", ruby: nil))
        XCTAssertEqual(parsed1.segments[4], LyricRubySegment(base: "光", ruby: "ひかり"))

        let parsedBrace = LyricModel.parseRuby("夜空に{星屑|ほしくず}が降る")
        XCTAssertEqual(parsedBrace.plain, "夜空に星屑が降る")
        XCTAssertEqual(parsedBrace.segments[1], LyricRubySegment(base: "星屑", ruby: "ほしくず"))

        // Heavy ruby lines retain structured Furigana instead of discarding readings while keeping clean `lineText`.
        let doc = LyricsDocument(synced: true, lines: [
            LyricLinePayload(t: 1000, text: "作詞：テスト", sub: nil, d: nil, duet: nil, w: nil, bg: nil),
            LyricLinePayload(t: 5000, text: "花束(はなたば)を抱(だ)いて歩(ある)く", sub: "捧着花束前行", d: nil, duet: nil, w: nil, bg: nil),
            LyricLinePayload(t: 10000, text: "涙(なみだ)の跡(あと)が光(ひか)る", sub: "泪痕闪耀", d: nil, duet: nil, w: nil, bg: nil)
        ])
        let items = LyricModel.buildItems(from: doc)
        let firstSung = try XCTUnwrap(items.first(where: \.isPlayableLine))
        XCTAssertEqual(firstSung.lineText, "花束を抱いて歩く")
        XCTAssertTrue(firstSung.hasRuby)
        XCTAssertEqual(firstSung.rubySegments.first, LyricRubySegment(base: "花束", ruby: "はなたば"))
    }

    @MainActor
    func testLyricOffsetPreservesQuarterSecondPrecision() throws {
        let db = try LibraryDatabase()
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        store.isDemoMode = true
        let doc = LyricsDocument(synced: true, lines: [
            LyricLinePayload(t: 1000, text: "Hello", sub: nil, d: nil, duet: nil, w: nil, bg: nil)
        ])
        let song = Song(id: "song-offset-1", title: "Hello", artist: "A", album: "Al")
        db.saveLyrics(doc, for: song.id)
        store.ensureLyricsLoaded(for: song)

        store.adjustLyricOffset(deltaSeconds: 0.25)
        XCTAssertEqual(store.lyricOffsetSeconds, 0.25, accuracy: 0.001)
        store.adjustLyricOffset(deltaSeconds: 0.25)
        XCTAssertEqual(store.lyricOffsetSeconds, 0.50, accuracy: 0.001)
        store.adjustLyricOffset(deltaSeconds: -0.05)
        XCTAssertEqual(store.lyricOffsetSeconds, 0.45, accuracy: 0.001)
    }

    @MainActor
    func testHandoffPayloadEffectivePositionAndStaleness() throws {
        let now = Date(timeIntervalSince1970: 1_750_000_100)
        let recentDate = now.addingTimeInterval(-12.5)
        let iso = ISO8601DateFormatter()
        iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]

        let song = Song(id: "s1", title: "夜に駆ける", artist: "YOASOBI", album: "THE BOOK", duration: 260)
        let playing = HandoffPayload(
            device: "macbook-yinqi",
            song: song,
            queue: [song],
            queueIndex: 0,
            position: 40.0,
            duration: 260.0,
            status: "playing",
            repeat: "off",
            updatedAt: iso.string(from: recentDate)
        )
        XCTAssertFalse(playing.isStale(now: now))
        XCTAssertEqual(playing.effectivePosition(now: now), 52.5, accuracy: 0.25)
        XCTAssertEqual(playing.deviceLabel, "Mac")

        let paused = HandoffPayload(
            device: "macbook-yinqi",
            song: song,
            queue: [song],
            queueIndex: 0,
            position: 40.0,
            duration: 260.0,
            status: "paused",
            repeat: "off",
            updatedAt: iso.string(from: recentDate)
        )
        XCTAssertEqual(paused.effectivePosition(now: now), 40.0, accuracy: 0.01)

        let staleDate = now.addingTimeInterval(-90_000)
        let stale = HandoffPayload(
            device: "iphone-yinqi",
            song: song,
            queue: [song],
            queueIndex: 0,
            position: 10.0,
            duration: 260.0,
            status: "playing",
            repeat: "off",
            updatedAt: iso.string(from: staleDate)
        )
        XCTAssertTrue(stale.isStale(now: now))
        XCTAssertEqual(stale.deviceLabel, "iPhone")
    }

    @MainActor
    func testRemoteSessionCommandsAndAvoidListRestoration() throws {
        let db = try LibraryDatabase()
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        store.isDemoMode = true
        let s1 = Song(id: "cmd-s1", title: "Track 1", artist: "Artist", album: "Album", duration: 200)
        let s2 = Song(id: "cmd-s2", title: "Track 2", artist: "Artist", album: "Album", duration: 210)
        store.player.restoreQueue(QueueSnapshot(songs: [s1], index: 0, position: 15), play: false)

        let seekCmd = try JSONDecoder().decode(
            MusicSessionCommand.self,
            from: Data(#"{"id":101,"action":"seek","args":{"position":88.5}}"#.utf8)
        )
        XCTAssertTrue(store.executeRemoteSessionCommand(seekCmd).0)
        XCTAssertEqual(store.player.position, 88.5, accuracy: 0.2)

        let appendCmd = try JSONDecoder().decode(
            MusicSessionCommand.self,
            from: Data(#"{"id":102,"action":"append_picks","args":{"songs":[{"id":"cmd-s2","title":"Track 2","artist":"Artist","album":"Album","duration":210}]}}"#.utf8)
        )
        XCTAssertTrue(store.executeRemoteSessionCommand(appendCmd).0)
        XCTAssertEqual(store.player.queue.songs.map(\.id), ["cmd-s1", s2.id])

        let pauseCmd = try JSONDecoder().decode(
            MusicSessionCommand.self,
            from: Data(#"{"id":103,"action":"pause","args":{}}"#.utf8)
        )
        XCTAssertTrue(store.executeRemoteSessionCommand(pauseCmd).0)
        XCTAssertFalse(store.player.wantsPlayback)

        let avoidRes = try JSONDecoder().decode(
            AvoidListResponse.self,
            from: Data(#"{"songs":[{"song_id":"cmd-s1","title":"Track 1","artist":"Artist"}]}"#.utf8)
        )
        XCTAssertEqual(avoidRes.songs.count, 1)
        store.avoidSongs = avoidRes.songs
        store.restoreAvoidedSong(avoidRes.songs[0])
        XCTAssertTrue(store.avoidSongs.isEmpty)
    }

    @MainActor
    func testUserVolumePersistsAcrossPauseSeekAndRemoteCommandWithoutSnappingToOne() throws {
        let dir = FileManager.default.temporaryDirectory.appending(component: "yinqi-vol-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let wav = dir.appending(component: "tone.wav")
        try writeSilentWAV(to: wav)

        let song = Song(id: "vol-1", title: "Vol Track", artist: "A", album: "Al", duration: 60)
        let defaults = UserDefaults(suiteName: "yinqi-vol-\(UUID().uuidString)")!
        let player = MusicPlayer(
            storage: PlaybackStorage(defaults: defaults),
            log: ProbeLog(directory: dir, diskWritesEnabled: false),
            integrateWithSystem: false,
            resolve: { _, _ in
                StreamTarget(url: wav, source: .local, variant: .original, profile: .ios, resolutionMS: 0)
            },
            cover: { _ in nil },
            onUnauthorized: {}
        )
        player.setUserVolume(0.25)
        XCTAssertEqual(player.userVolume, 0.25, accuracy: 0.001)
        XCTAssertEqual(player.avPlayer.volume, 0.25, accuracy: 0.001)

        player.replaceQueue([song], at: 0, playSource: "library")
        player.pause()
        XCTAssertEqual(player.avPlayer.volume, 0.25, accuracy: 0.001)

        player.seek(to: 12)
        XCTAssertEqual(player.avPlayer.volume, 0.25, accuracy: 0.001)

        let store = YinqiStore(database: try LibraryDatabase(), enableNetworkMonitor: false)
        let volCmd = try JSONDecoder().decode(
            MusicSessionCommand.self,
            from: Data(#"{"id":201,"action":"volume","args":{"volume":0.35}}"#.utf8)
        )
        XCTAssertTrue(store.executeRemoteSessionCommand(volCmd).0)
        XCTAssertEqual(store.player.userVolume, 0.35, accuracy: 0.001)
        XCTAssertEqual(store.player.avPlayer.volume, 0.35, accuracy: 0.001)
    }

    @MainActor
    func testProbeLogDefaultDirectoryOnMacOSAvoidsUserDocuments() {
        #if os(macOS)
        let path = ProbeLog.defaultDirectory.standardizedFileURL.path
        let docsPath = URL.documentsDirectory.standardizedFileURL.path
        XCTAssertFalse(path.hasPrefix(docsPath), "Non-sandboxed macOS ProbeLog must not write into ~/Documents: \(path)")
        XCTAssertTrue(path.contains("Caches"), "Expected macOS ProbeLog under Caches, got: \(path)")
        #endif
    }

    @MainActor
    func testSignOutClearsLocalDatabaseQueueAndReturnsToSignIn() throws {
        let dir = FileManager.default.temporaryDirectory.appending(component: "yinqi-signout-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let db = try LibraryDatabase()
        let song = Song(id: "so-1", title: "SignOut Track", artist: "Artist", album: "Album", duration: 120)
        let snap = CatalogSnapshot(version: "v1", songs: [song], albums: [], artists: [], playlists: [])
        try db.replaceCatalog(snap)
        db.setMeta("has_signed_in", value: "1")

        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        store.hasEverSignedIn = true
        store.player.replaceQueue([song], at: 0, playSource: "library")
        XCTAssertTrue(store.canEnterApp)
        XCTAssertEqual(store.catalogCount, 1)

        store.library.signOut()

        XCTAssertFalse(store.canEnterApp)
        XCTAssertFalse(store.hasEverSignedIn)
        XCTAssertEqual(store.catalogCount, 0)
        XCTAssertTrue(store.player.queue.songs.isEmpty)
        XCTAssertNil(db.meta("has_signed_in"))
    }

    @MainActor
    func testAudioCacheManualRetryBypassesWifiOnlyPolicyOnCellular() async throws {
        let dir = FileManager.default.temporaryDirectory.appending(component: "yinqi-retry-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let db = try LibraryDatabase()
        let started = expectation(description: "manual retry starts on cellular even with wifiOnlyDownloads=true")
        let song = Song(id: "cell-1", title: "Cell Track", artist: "A", album: "Al", duration: 60, suffix: "m4a")
        let manager = AudioCacheManager(
            db: db,
            directory: dir,
            resolveTarget: { _, _ in
                started.fulfill()
                throw CancellationError()
            },
            fetchFile: { _ in
                throw CancellationError()
            }
        )
        manager.wifiOnlyDownloads = true
        manager.updateNetwork(.cellular)
        manager.retryDownload(song)
        await fulfillment(of: [started], timeout: 2.0)
    }

    func testSongHydratedFillsLibraryAudioMetadataAndPreservesRecommendationFields() {
        let radioSong = Song(
            id: "lib-flac-1",
            title: "サンクチュアリ",
            artist: "鹿乃",
            album: "nowhere",
            duration: 236,
            suffix: nil,
            bitRate: nil,
            recBatch: "batch-42",
            recSurface: "radio",
            playSource: "radio",
            reasonTag: "新歌雷达",
            queuedBy: "nijika"
        )
        let librarySong = Song(
            id: "lib-flac-1",
            title: "サンクチュアリ",
            artist: "鹿乃",
            album: "nowhere",
            duration: 236,
            suffix: "flac",
            bitRate: 1072,
            coverArt: "al-1",
            artistId: "ar-1",
            albumId: "al-1",
            size: 31_648_163,
            trackGain: -4.2,
            trackPeak: 0.98,
            albumGain: -3.9,
            albumPeak: 1.0
        )
        let hydrated = radioSong.hydrated(with: librarySong)
        XCTAssertEqual(hydrated.suffix, "flac")
        XCTAssertEqual(hydrated.bitRate, 1072)
        XCTAssertEqual(hydrated.size, 31_648_163)
        XCTAssertEqual(hydrated.artistId, "ar-1")
        XCTAssertEqual(hydrated.albumId, "al-1")
        XCTAssertEqual(hydrated.trackGain ?? 0, -4.2, accuracy: 0.001)
        XCTAssertEqual(hydrated.albumGain ?? 0, -3.9, accuracy: 0.001)
        XCTAssertEqual(hydrated.recBatch, "batch-42")
        XCTAssertEqual(hydrated.recSurface, "radio")
        XCTAssertEqual(hydrated.reasonTag, "新歌雷达")
        XCTAssertEqual(hydrated.queuedBy, "nijika")
    }

    func testLocalAudioCacheProxyUsesMimeExtensionWhenSuffixMissingAndIgnoresOctetStream() async throws {
        var payload = Data([0x66, 0x4C, 0x61, 0x43])
        payload.append(Data((4..<4096).map { UInt8($0 & 0xFF) }))
        let dir = FileManager.default.temporaryDirectory.appending(component: "YinqiProxyMime-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }

        let upstreamQueue = DispatchQueue(label: "test.upstream.octet")
        let params = NWParameters.tcp
        params.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: .any)
        let upstreamListener = try NWListener(using: params)
        let listenerReady = expectation(description: "octet upstream listener ready")
        upstreamListener.stateUpdateHandler = { state in
            if case .ready = state { listenerReady.fulfill() }
        }
        upstreamListener.newConnectionHandler = { conn in
            conn.start(queue: upstreamQueue)
            conn.receive(minimumIncompleteLength: 1, maximumLength: 8192) { data, _, _, _ in
                let headerText = data.flatMap { String(data: $0, encoding: .utf8) } ?? ""
                let parsed = LocalProxyHTTPRequest.parse(headerText)
                let start = Int(parsed?.rangeStart ?? 0)
                let end = min(payload.count - 1, Int(parsed?.rangeEnd ?? Int64(payload.count - 1)))
                let slice = payload[start...end]
                let statusLine = parsed?.hasRange == true ? "HTTP/1.1 206 Partial Content" : "HTTP/1.1 200 OK"
                // Mimic 115CDN returning generic application/octet-stream for FLAC audio.
                var resp = "\(statusLine)\r\nContent-Type: application/octet-stream\r\nContent-Length: \(slice.count)\r\nAccept-Ranges: bytes\r\n"
                if parsed?.hasRange == true {
                    resp += "Content-Range: bytes \(start)-\(end)/\(payload.count)\r\n"
                }
                resp += "Connection: close\r\n\r\n"
                var wire = Data(resp.utf8)
                wire.append(slice)
                conn.send(content: wire, isComplete: true, completion: .contentProcessed { _ in conn.cancel() })
            }
        }
        upstreamListener.start(queue: upstreamQueue)
        defer { upstreamListener.cancel() }
        await fulfillment(of: [listenerReady], timeout: 3.0)
        let upstreamPort = try XCTUnwrap(upstreamListener.port?.rawValue)

        let proxy = LocalAudioCacheProxy(partsDirectory: dir)
        defer { proxy.stop() }
        let proxyPort = await proxy.ensureStarted(timeoutSeconds: 2.0)
        XCTAssertGreaterThan(proxyPort, 0)

        let suffixlessSong = Song(id: "flac-no-suffix", title: "Sanctuary", artist: "Kano", album: "nowhere", suffix: nil)
        let upstreamTarget = StreamTarget(
            url: URL(string: "http://127.0.0.1:\(upstreamPort)/raw-download")!,
            source: .direct, variant: .original, profile: .ios, resolutionMS: 5, isMP4Indexed: false, mimeType: "audio/flac"
        )
        let proxied = try XCTUnwrap(proxy.proxyTarget(for: suffixlessSong, upstream: upstreamTarget, onCommit: nil))
        XCTAssertEqual(proxied.url.pathExtension, "flac", "Proxy must derive .flac from target.mimeType when song.suffix is nil")

        var rangeReq = URLRequest(url: proxied.url)
        rangeReq.setValue("bytes=0-1023", forHTTPHeaderField: "Range")
        let (chunk, resp) = try await URLSession.shared.data(for: rangeReq)
        let http = try XCTUnwrap(resp as? HTTPURLResponse)
        XCTAssertEqual(http.statusCode, 206)
        XCTAssertEqual(chunk, payload[0...1023])
        XCTAssertEqual(
            http.value(forHTTPHeaderField: "Content-Type")?.lowercased(),
            "audio/flac",
            "Generic upstream application/octet-stream must not overwrite known audio/flac MIME"
        )
        let entry = try XCTUnwrap(proxy.streamEntry(forSongID: suffixlessSong.id))
        XCTAssertEqual(entry.metadata().contentType, "audio/flac")
    }

    @MainActor
    func testPlayerHandlesFailedItemEvenAfterAVQueuePlayerRemovesCurrentItem() async throws {
        let defaults = try XCTUnwrap(UserDefaults(suiteName: "YinqiTests.\(UUID())"))
        defer { defaults.removeObject(forKey: "playback.queue") }
        let dir = FileManager.default.temporaryDirectory.appending(component: "yinqi-failed-item-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        // Write FLAC magic bytes into an .m4a file to reproduce AVFoundation -12848 where AVQueuePlayer
        // removes the failed item from avPlayer.currentItem before the KVO status task fires on MainActor.
        let mismatched = dir.appending(component: "mismatched.m4a")
        try Data([0x66, 0x4C, 0x61, 0x43, 0x00, 0x00, 0x00, 0x22, 0x10, 0x00, 0x10, 0x00]).write(to: mismatched)

        var resolveCount = 0
        let player = MusicPlayer(
            storage: PlaybackStorage(defaults: defaults),
            log: ProbeLog(directory: dir),
            integrateWithSystem: false,
            resolve: { _, _ in
                resolveCount += 1
                return StreamTarget(
                    url: mismatched,
                    source: .direct,
                    variant: .original,
                    profile: .ios,
                    resolutionMS: 1,
                    isMP4Indexed: false,
                    mimeType: "audio/mp4"
                )
            },
            cover: { _ in nil },
            onUnauthorized: {}
        )
        player.updateNetwork(.wifi)
        player.replaceQueue([testSong("bad-m4a", suffix: "m4a")], at: 0)

        let deadline = ContinuousClock.now + .seconds(5)
        while ContinuousClock.now < deadline && (player.isLoading || player.failure == nil) {
            try? await Task.sleep(for: .milliseconds(50))
        }

        XCTAssertFalse(player.isLoading, "Player must not stay stuck in infinite loading after AVPlayerItem fails")
        XCTAssertNotNil(player.failure, "Player must surface failure instead of silently swallowing AVQueuePlayer removal")
        XCTAssertFalse(player.wantsPlayback)
        XCTAssertEqual(resolveCount, 2, "Player must retry once before surfacing failure")
    }
}


private func writeSilentWAV(to url: URL) throws {
    // PCM, 8 kHz, 16 bit, mono, one second.
    let header: [UInt8] = [
        0x52, 0x49, 0x46, 0x46, 0xa4, 0x3e, 0, 0, 0x57, 0x41, 0x56, 0x45,
        0x66, 0x6d, 0x74, 0x20, 16, 0, 0, 0, 1, 0, 1, 0,
        0x40, 0x1f, 0, 0, 0x80, 0x3e, 0, 0, 2, 0, 16, 0,
        0x64, 0x61, 0x74, 0x61, 0x80, 0x3e, 0, 0
    ]
    var wave = Data(header)
    wave.append(Data(count: 16_000))
    try wave.write(to: url)


}
