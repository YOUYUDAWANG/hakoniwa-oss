import AVFoundation
import CoreGraphics
import Foundation
import SwiftUI
#if canImport(UIKit)
import UIKit
#endif
import XCTest
@testable import Yinqi

/// Deterministic SplitMix64 PRNG so every randomized property test is 100% reproducible.
private struct SeededRNG {
    var state: UInt64
    init(seed: UInt64 = 0x5949_4E51_4931_3030) { self.state = seed }

    mutating func nextUInt64() -> UInt64 {
        state &+= 0x9E37_79B9_7F4A_7C15
        var z = state
        z = (z ^ (z >> 30)) &* 0xBF58_476D_1CE4_E5B9
        z = (z ^ (z >> 27)) &* 0x94D0_49BB_1331_11EB
        return z ^ (z >> 31)
    }

    mutating func int(in range: ClosedRange<Int>) -> Int {
        let span = UInt64(range.upperBound - range.lowerBound + 1)
        return range.lowerBound + Int(nextUInt64() % span)
    }

    mutating func double(in range: ClosedRange<Double>) -> Double {
        let u = Double(nextUInt64() >> 11) / Double(1 << 53)
        return range.lowerBound + u * (range.upperBound - range.lowerBound)
    }

    mutating func bool(_ trueProb: Double = 0.5) -> Bool { double(in: 0...1) < trueProb }

    mutating func pick<T>(_ array: [T]) -> T { array[int(in: 0...(array.count - 1))] }

    mutating func nastyDouble(normal: ClosedRange<Double>) -> Double {
        switch int(in: 0...19) {
        case 0: return .nan
        case 1: return .infinity
        case 2: return -.infinity
        case 3: return 0
        case 4: return -0.0
        default: return double(in: normal)
        }
    }
}

/// Property-based & concurrency counterexample suite encoding historical Yinqi iOS bug fixes,
/// finite-state exhaustive truth tables, and async/cache/refactor differential invariants.
final class YinqiPropertyTests: XCTestCase {

    func makeSong(
        _ id: String,
        suffix: String? = "flac",
        artist: String = "Artist",
        albumId: String? = "al-1",
        artistId: String? = "ar-1",
        coverArt: String? = nil,
        starred: Bool? = false
    ) -> Song {
        Song(
            id: id, title: "Title \(id)", artist: artist, album: "Album",
            duration: 210, suffix: suffix, bitRate: 900, coverArt: coverArt,
            artistId: artistId, albumId: albumId, starred: starred
        )
    }

    // MARK: 1. Queue State Machine, Shuffle Multiset Bijection & Bounds

    @MainActor
    func testProperty_QueueStateMachine_PreservesBoundsShuffleBijectionAndEmptyRadioClear() throws {
        var rng = SeededRNG(seed: 1001)
        let suite = "YinqiProp.Queue.\(UUID())"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let logDir = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: logDir) }

        let player = MusicPlayer(
            storage: PlaybackStorage(defaults: defaults),
            log: ProbeLog(directory: logDir),
            integrateWithSystem: false,
            initialSignedIn: true,
            resolve: { _, _ in throw MusicHTTPError.invalidResponse },
            cover: { _ in nil },
            onUnauthorized: {}
        )

        let pool = (0..<8).map { makeSong("s\($0)") }

        func verifyInvariants(step: Int, op: String) {
            let q = player.queue
            if q.songs.isEmpty {
                XCTAssertEqual(q.index, 0, "Step \(step) (\(op)): empty queue must have index 0")
                XCTAssertNil(q.current)
                XCTAssertNil(player.activeRadioStationID, "Step \(step) (\(op)): empty queue kept radioStationID")
                XCTAssertNil(player.activeRadioTitle, "Step \(step) (\(op)): empty queue kept radioTitle")
                XCTAssertFalse(player.shuffleEnabled, "Step \(step) (\(op)): empty queue kept shuffleEnabled")
            } else {
                XCTAssertTrue(q.songs.indices.contains(q.index), "Step \(step) (\(op)): index OOB")
                XCTAssertNotNil(q.current)
            }
            XCTAssertTrue(player.position.isFinite && player.position >= 0, "Step \(step) (\(op)): invalid position")
            XCTAssertTrue(q.position.isFinite && q.position >= 0)
            if q.songs.count <= 1 {
                XCTAssertFalse(player.shuffleEnabled, "Step \(step) (\(op)): <=1 song queue stuck in shuffle")
            }
            let snap = player.snapshot
            if player.shuffleEnabled {
                let unshuf = snap.unshuffledSongs ?? []
                XCTAssertEqual(
                    unshuf.map(\.id).sorted(),
                    q.songs.map(\.id).sorted(),
                    "Step \(step) (\(op)): unshuffledSongs broke multiset bijection"
                )
            }
        }

        for step in 0..<300 {
            let op: String
            switch rng.int(in: 0...10) {
            case 0:
                let n = rng.int(in: 0...7)
                let songs = (0..<n).map { _ in rng.pick(pool) }
                let idx = rng.int(in: -3...(n + 3))
                let radio = rng.bool(0.4) ? "st-\(rng.int(in: 1...3))" : nil
                player.replaceQueue(songs, at: idx, radioStationID: radio, radioTitle: radio, shuffled: rng.bool())
                op = "replaceQueue(n=\(n))"
            case 1:
                let curBefore = player.current?.id
                player.toggleShuffle()
                if let curBefore, !player.queue.songs.isEmpty {
                    XCTAssertEqual(player.current?.id, curBefore, "Step \(step): toggleShuffle changed current song")
                }
                op = "toggleShuffle"
            case 2:
                player.playNext(rng.pick(pool)); op = "playNext"
            case 3:
                player.appendToQueue(rng.pick(pool)); op = "appendToQueue"
            case 4:
                let batch = (0..<rng.int(in: 0...4)).map { _ in rng.pick(pool) }
                player.appendRadioSongs(batch); op = "appendRadioSongs"
            case 5:
                let batch = (0..<rng.int(in: 0...4)).map { _ in rng.pick(pool) }
                player.replaceUpcomingRadioSongs(batch); op = "replaceUpcomingRadioSongs"
            case 6:
                let i = rng.int(in: -2...(player.queue.songs.count + 2))
                player.removeQueueItem(at: i); op = "removeQueueItem(\(i))"
            case 7:
                let from = IndexSet(integer: rng.int(in: -1...(player.queue.songs.count + 1)))
                let dest = rng.int(in: -1...(player.queue.songs.count + 2))
                player.moveQueueItem(from: from, to: dest); op = "moveQueueItem"
            case 8:
                let prevCount = player.queue.songs.count
                let target = rng.int(in: -2...(prevCount + 2))
                player.jumpToQueueIndex(target)
                XCTAssertEqual(player.queue.songs.count, prevCount, "jumpToQueueIndex must never shrink queue")
                op = "jumpToQueueIndex(\(target))"
            case 9:
                player.clearUpcomingQueue(); op = "clearUpcomingQueue"
            default:
                player.keepOnlyCurrentSong(); op = "keepOnlyCurrentSong"
            }
            verifyInvariants(step: step, op: op)
        }
    }

    // MARK: 2. QueueSnapshot Corruption Resilience & Handoff Windowing

    func testProperty_QueueSnapshotAndHandoffWindow_AlwaysAlignCurrentTrack() {
        var rng = SeededRNG(seed: 1002)
        for _ in 0..<250 {
            let count = rng.int(in: 0...220)
            let songs = (0..<count).map { makeSong("h\($0)") }
            let rawIndex = rng.int(in: -25...(count + 25))
            let rawPos = rng.nastyDouble(normal: -50...500)
            let snap = QueueSnapshot(songs: songs, index: rawIndex, position: rawPos)
            XCTAssertTrue(snap.position.isFinite && snap.position >= 0)
            if count == 0 {
                XCTAssertEqual(snap.index, 0)
                XCTAssertEqual(snap.position, 0)
            } else {
                XCTAssertTrue((0..<count).contains(snap.index))
            }

            let limit = rng.int(in: 1...150)
            let win = MusicHTTP.handoffWindow(queue: songs, queueIndex: rawIndex, limit: limit)
            XCTAssertEqual(win.songs.count, min(count, limit))
            if count > 0 {
                let expectedClamped = min(max(rawIndex, 0), count - 1)
                XCTAssertTrue(win.songs.indices.contains(win.index))
                XCTAssertEqual(win.songs[win.index].id, songs[expectedClamped].id)
            } else {
                XCTAssertEqual(win.index, 0)
            }
        }
        for bad in [Data(), Data("{}".utf8), Data("{\"songs\":\"bad\"}".utf8), Data([0xFF, 0xFE, 0x00])] {
            XCTAssertEqual(QueueSnapshot.restore(from: bad), .empty)
        }
    }
}

extension YinqiPropertyTests {

    // MARK: 3. Network -> StreamProfile Exhaustive 2^5 Truth Table

    func testProperty_NetworkClassify_ExhaustiveTruthTable() {
        let bools = [false, true]
        for connected in bools {
            for cellular in bools {
                for wifi in bools {
                    for expensive in bools {
                        for wired in bools {
                            let kind = NetworkKind.classify(
                                connected: connected, cellular: cellular, wifi: wifi,
                                expensive: expensive, wired: wired
                            )
                            if !connected {
                                XCTAssertEqual(kind, .offline)
                                XCTAssertFalse(kind.isOnline)
                            } else {
                                XCTAssertTrue(kind.isOnline)
                                if cellular || expensive {
                                    XCTAssertEqual(kind.profile, .saver, "Metered path must always use saver")
                                    XCTAssertFalse(kind.isUnmetered)
                                } else {
                                    XCTAssertEqual(kind.profile, .ios)
                                    XCTAssertEqual(kind.isUnmetered, wifi || wired)
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    // MARK: 4. Stream Security, Precise FLAC Timing & Log Sanitization

    func testProperty_StreamOptionsAndLogRedaction_NeverLeakSecrets() throws {
        var rng = SeededRNG(seed: 1004)
        let cookie = try XCTUnwrap(HTTPCookie(properties: [
            .originURL: MusicHTTP.server, .domain: MusicHTTP.server.host!, .path: "/api/music/stream/",
            .name: MusicHTTP.sessionCookieName, .value: "secret-tok", .secure: "TRUE"
        ]))
        let suffixes: [String?] = [nil, "", "flac", "FLAC", "FlAc", "mp3", "m4a", "opus", "ogg", "wav"]
        for source in [StreamSource.local, .direct, .hakoniwa] {
            for variant in [StreamVariant.original, .apple, .saver] {
                for profile in [StreamProfile.ios, .saver] {
                    let target = StreamTarget(
                        url: MusicHTTP.server, source: source, variant: variant,
                        profile: profile, resolutionMS: 5, cookie: cookie
                    )
                    for suffix in suffixes {
                        let opts = target.assetOptions(for: makeSong("x", suffix: suffix))
                        let precise = opts[AVURLAssetPreferPreciseDurationAndTimingKey] as? Bool
                        XCTAssertEqual(precise, (variant == .original && suffix?.lowercased() == "flac") ? true : nil)
                        if source == .hakoniwa {
                            XCTAssertNotNil(opts[AVURLAssetHTTPCookiesKey])
                        } else {
                            XCTAssertNil(opts[AVURLAssetHTTPCookiesKey], "Cookies MUST NEVER attach to \(source)")
                        }
                    }
                }
            }
        }
        for i in 0..<60 {
            let secret = "hk_secret_\(i)_\(rng.nextUInt64())"
            let err = NSError(domain: "https://evil/\(secret)", code: rng.int(in: -9999...9999), userInfo: [
                NSLocalizedDescriptionKey: "token=\(secret)",
                NSLocalizedFailureReasonErrorKey: "cookie=\(secret)"
            ])
            let rec = ProbeRecord(
                event: .error, song: nil, target: nil, duration: rng.nastyDouble(normal: -5...500),
                position: rng.nastyDouble(normal: -5...500), sampleRate: rng.nastyDouble(normal: 0...96000),
                outputPorts: [], network: .wifi, visibility: .foreground, error: err
            )
            let out = String(decoding: try JSONEncoder().encode(rec), as: UTF8.self)
            XCTAssertFalse(out.contains(secret), "ProbeRecord leaked secret!")
            for stage in [LoginStage.options, .passkey, .verify, .keychain] {
                if let lf = LoginFailure(stage: stage, error: err) {
                    let lOut = String(decoding: try JSONEncoder().encode(lf), as: UTF8.self)
                    XCTAssertFalse(lOut.contains(secret), "LoginFailure(\(stage)) leaked secret!")
                    XCTAssertEqual(lf.domain, "other")
                }
            }
        }
    }

    // MARK: 5. AudioCache Magic-Byte Sniffing, Dual-Tier Upgrade & Self-Healing

    @MainActor
    func testProperty_AudioCache_SniffingDualTierAndSelfHealing() throws {
        var rng = SeededRNG(seed: 1005)
        let db = try LibraryDatabase()
        let dir = FileManager.default.temporaryDirectory.appending(component: "yinqi-prop-cache-\(UUID())")
        defer { try? FileManager.default.removeItem(at: dir) }
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)

        let cache = AudioCacheManager(
            db: db, directory: dir,
            resolveTarget: { _, _ in throw MusicHTTPError.noSession },
            fetchFile: { _ in throw MusicHTTPError.noSession }
        )

        let poisons: [(Data, String?)] = [
            (Data("<!DOCTYPE html><html>502</html>".utf8) + Data(repeating: 0x20, count: 5000), "text/html"),
            (Data("{\"error\":\"denied\"}".utf8) + Data(repeating: 0x20, count: 5000), "application/json"),
            (Data("OggS".utf8) + Data(repeating: 0x33, count: 5000), "audio/ogg"),
            (Data(repeating: 0x11, count: 128), "audio/mp4"),
            (Data("<html>error".utf8) + Data(repeating: 0x20, count: 5000), "application/octet-stream")
        ]
        for (idx, (payload, mime)) in poisons.enumerated() {
            let s = makeSong("poison-\(idx)", suffix: "flac")
            let tmp = dir.appending(component: "p-\(idx).tmp")
            try payload.write(to: tmp)
            XCTAssertThrowsError(try cache.commitDownloadedFile(from: tmp, song: s, variant: .original, tier: .auto, mimeType: mime))
            XCTAssertFalse(cache.isCached(s.id))
        }

        let validHeaders: [(Data, String, String)] = [
            (Data("fLaC".utf8), "application/octet-stream", "flac"),
            (Data("ID3".utf8) + Data([3, 0]), "audio/mpeg", "mp3"),
            (Data([0, 0, 0, 24]) + Data("ftypM4A ".utf8), "audio/mp4", "m4a"),
            (Data("RIFF".utf8) + Data([0, 0, 0, 0]) + Data("WAVE".utf8), "audio/wav", "wav")
        ]
        let songs = (0..<8).map { makeSong("c\($0)", suffix: "flac") }
        cache.protectedSongID = "c0"

        for step in 0..<80 {
            let s = rng.pick(songs)
            switch rng.int(in: 0...4) {
            case 0, 1:
                let (hdr, mime, expectedExt) = rng.pick(validHeaders)
                let variant: StreamVariant = rng.bool() ? .original : .saver
                let tier: AudioCacheTier = rng.bool() ? .pinned : .auto
                let tmp = dir.appending(component: "v-\(step).tmp")
                try (hdr + Data(repeating: 0x44, count: 5000)).write(to: tmp)
                try cache.commitDownloadedFile(from: tmp, song: s, variant: variant, tier: tier, mimeType: mime)
                if variant == .original {
                    let recs = db.audioCacheRecords(songID: s.id)
                    XCTAssertFalse(recs.contains { $0.variant == .saver }, "Step \(step): saver survived original commit")
                }
                if let target = cache.localTarget(for: s, network: .offline, touch: false), variant == .original {
                    XCTAssertEqual(target.url.pathExtension, expectedExt)
                }
            case 2:
                let pinnedBefore = cache.pinnedSongIDs
                let protWasCached = cache.isCached("c0")
                cache.clearAutoCache()
                XCTAssertTrue(pinnedBefore.isSubset(of: cache.pinnedSongIDs))
                if protWasCached { XCTAssertTrue(cache.isCached("c0")) }
            case 3:
                if let hit = cache.localTarget(for: s, network: .offline, touch: false) {
                    try Data().write(to: hit.url)
                    _ = cache.localTarget(for: s, network: .offline, touch: false)
                }
            default:
                cache.removeDownload(songID: s.id)
                XCTAssertFalse(cache.isCached(s.id))
            }
            for net in [NetworkKind.wifi, .cellular, .offline] {
                XCTAssertEqual(
                    cache.hasLocalTarget(for: s, network: net),
                    cache.localTarget(for: s, network: net, touch: false) != nil,
                    "Step \(step): hasLocalTarget diverged from localTarget on \(net)"
                )
            }
        }
    }
}

extension YinqiPropertyTests {

    // MARK: 6. LyricEngine: StageLayout, WordMotion, Interlude & Out-of-Order Timestamps

    func testProperty_LyricEngine_LayoutPhysicsAndOutOfOrderInvariants() {
        var rng = SeededRNG(seed: 1006)

        for _ in 0..<200 {
            let n = rng.int(in: 0...40)
            let heights = (0..<n).map { _ in CGFloat(rng.nastyDouble(normal: -30...120)) }
            let spacing = CGFloat(rng.nastyDouble(normal: -20...40))
            let layout = LyricStageLayout(heights: heights, spacing: spacing)
            XCTAssertEqual(layout.tops.count, n)
            for i in 0..<n {
                XCTAssertTrue(layout.tops[i].isFinite && layout.tops[i] >= 0)
                if i > 0 { XCTAssertGreaterThanOrEqual(layout.tops[i], layout.tops[i - 1]) }
            }
            let r = layout.scrollRange
            XCTAssertTrue(r.lowerBound.isFinite && r.upperBound.isFinite && r.lowerBound <= r.upperBound)
        }

        for _ in 0..<250 {
            let words = (0..<rng.int(in: 1...8)).map { _ in
                LyricWord(
                    offsetMS: rng.nastyDouble(normal: -500...5000),
                    durationMS: rng.nastyDouble(normal: -200...3000),
                    text: rng.pick(["光", "夏", "hello", "世界は巡る", " "])
                )
            }
            let states = LyricModel.wordMotion(
                words: words,
                lineStartMS: rng.nastyDouble(normal: 0...200_000),
                nowMS: rng.nastyDouble(normal: -1000...250_000),
                leadMS: rng.nastyDouble(normal: -100...100)
            )
            XCTAssertEqual(states.count, words.count)
            for (w, st) in zip(words, states) {
                XCTAssertTrue(st.progress.isFinite && st.progress >= 0 && st.progress <= 1)
                XCTAssertTrue(st.lift.isFinite && st.lift >= 0 && st.lift <= 1)
                XCTAssertTrue(st.glow.isFinite && st.glow >= 0 && st.glow <= 1)
                if w.durationMS.isFinite && w.durationMS < 1000 { XCTAssertEqual(st.glow, 0) }
            }

            let inter = LyricModel.interludeState(
                startMS: rng.nastyDouble(normal: 0...100_000),
                untilMS: rng.nastyDouble(normal: 0...120_000),
                nowMS: rng.nastyDouble(normal: -1000...130_000)
            )
            XCTAssertEqual(inter.dotOpacities.count, 3)
            XCTAssertTrue(inter.dotOpacities.allSatisfy { $0.isFinite && $0 >= 0 && $0 <= 1 })
            XCTAssertTrue(inter.scale.isFinite && inter.scale > 0)
            XCTAssertTrue(inter.containerOpacity.isFinite && inter.containerOpacity >= 0 && inter.containerOpacity <= 1)
        }

        for _ in 0..<120 {
            var lines: [LyricLinePayload] = [LyricLinePayload(t: 500, text: "作词：テスト", d: 1500)]
            for j in 0..<rng.int(in: 2...12) {
                let baseT = Double(5000 + j * 4000) + (rng.bool(0.2) ? -5000 : 0)
                lines.append(LyricLinePayload(t: max(1000, baseT), text: "歌詞行 \(j)", d: Double(rng.int(in: 1500...4500))))
            }
            let items = LyricModel.buildItems(from: LyricsDocument(synced: true, lines: lines))
            for _ in 0..<10 {
                let sec = rng.nastyDouble(normal: -5...80)
                let off = rng.nastyDouble(normal: -5...5)
                let res = LyricModel.activeIndices(in: items, atSeconds: sec, offsetSeconds: off)
                XCTAssertEqual(res.primary, LyricModel.activeIndex(in: items, atSeconds: sec, offsetSeconds: off))
                if let p = res.primary {
                    XCTAssertFalse(items[p].isCredit, "Credit line must never become active focal line")
                    XCTAssertTrue(res.active.contains(p))
                }
            }
        }

        let oooDoc = LyricsDocument(synced: true, lines: [
            LyricLinePayload(t: 12_000, text: "先写副歌", d: 2000),
            LyricLinePayload(t: 11_000, text: "倒序和声", d: 2000),
            LyricLinePayload(t: 15_000, text: "后续主歌", d: 2000)
        ])
        let oooItems = LyricModel.buildItems(from: oooDoc)
        let hitIdx = LyricModel.activeIndex(in: oooItems, atSeconds: 11.2, offsetSeconds: 0)
        XCTAssertEqual(hitIdx.flatMap { oooItems[$0].lineText }, "倒序和声")
    }

    // MARK: 7. ArtCropTransform Full-Bleed Zero Black Bars, Zero Distortion & Idempotency

    func testProperty_ArtCropTransform_FullBleedCoverageZeroDistortionAndIdempotency() {
        var rng = SeededRNG(seed: 1007)
        for _ in 0..<400 {
            let canvas = CGSize(width: rng.double(in: 200...1200), height: rng.double(in: 200...1200))
            let img = CGSize(width: rng.double(in: 100...3000), height: rng.double(in: 100...3000))
            let raw = ArtCropTransform(
                scale: rng.nastyDouble(normal: -2...6),
                offsetX: rng.nastyDouble(normal: -5...5),
                offsetY: rng.nastyDouble(normal: -5...5)
            )
            XCTAssertTrue(raw.scale >= ArtCropTransform.minScale && raw.scale <= ArtCropTransform.maxScale)
            XCTAssertTrue(raw.offsetX >= -1 && raw.offsetX <= 1 && raw.offsetY >= -1 && raw.offsetY <= 1)

            let moved = raw
                .applying(magnification: CGFloat(rng.nastyDouble(normal: -1...4)))
                .applying(
                    panDelta: CGSize(width: rng.nastyDouble(normal: -2000...2000), height: rng.nastyDouble(normal: -2000...2000)),
                    imageSize: img, canvasSize: canvas
                )
            let c1 = moved.clamped(imageSize: img, canvasSize: canvas)
            let c2 = c1.clamped(imageSize: img, canvasSize: canvas)
            XCTAssertEqual(c1, c2)

            let lay = c1.layout(imageSize: img, canvasSize: canvas)
            XCTAssertGreaterThanOrEqual(lay.renderedSize.width, canvas.width - 1e-4)
            XCTAssertGreaterThanOrEqual(lay.renderedSize.height, canvas.height - 1e-4)
            XCTAssertLessThanOrEqual(abs(lay.offset.width), lay.maxPan.width + 1e-4)
            XCTAssertLessThanOrEqual(abs(lay.offset.height), lay.maxPan.height + 1e-4)
            XCTAssertEqual(lay.renderedSize.width / lay.renderedSize.height, img.width / img.height, accuracy: 1e-3)
        }
        for bad in [CGSize(width: CGFloat.infinity, height: 1000), CGSize(width: CGFloat.nan, height: CGFloat.nan), CGSize(width: 0, height: -5)] {
            let lay = ArtCropTransform.identity.layout(imageSize: bad, canvasSize: bad)
            XCTAssertTrue(lay.renderedSize.width.isFinite && lay.renderedSize.height.isFinite)
            XCTAssertTrue(lay.offset.width.isFinite && lay.offset.height.isFinite)
        }
    }

    // MARK: 8. Song Art Orientation Partition, Cover Priority & Pin Isolation

    @MainActor
    func testProperty_SongArt_OrientationPartitionAndPinIsolation() throws {
        var rng = SeededRNG(seed: 1008)
        let db = try LibraryDatabase()
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        store.currentSongArtSongID = "prop-song"

        for _ in 0..<150 {
            let n = rng.int(in: 0...12)
            var imgs: [SongArtImage] = []
            if n > 0 {
                for k in 1...n {
                    let portrait = rng.bool()
                    let w = portrait ? rng.int(in: 700...1000) : rng.int(in: 1400...1800)
                    let h = portrait ? rng.int(in: 1300...1900) : rng.int(in: 800...1100)
                    imgs.append(SongArtImage(imageId: k, url: "/art/\(k)", width: w, height: h, orientation: portrait ? "portrait" : "landscape"))
                }
            }
            let pCov = imgs.filter(\.isPortrait).randomElement()?.imageId
            let lCov = imgs.filter { !$0.isPortrait }.randomElement()?.imageId
            store.applySongArtResponse(SongArtImagesResponse(
                ok: true, images: imgs, coverImageId: lCov, landscapeCoverImageId: lCov, portraitCoverImageId: pCov, activeJobs: 0
            ))

            let pOut = store.songArtImages(forLandscape: false)
            let lOut = store.songArtImages(forLandscape: true)
            XCTAssertTrue(pOut.allSatisfy(\.isPortrait))
            XCTAssertTrue(lOut.allSatisfy { !$0.isPortrait })
            XCTAssertEqual(pOut.count + lOut.count, imgs.count)
            if let pCov { XCTAssertEqual(pOut.first?.imageId, pCov) }
            if let lCov { XCTAssertEqual(lOut.first?.imageId, lCov) }

            if let pickP = pOut.last {
                let landBefore = (store.songArtCoverID(forLandscape: true), store.songArtImages(forLandscape: true).map(\.imageId))
                store.pinSongArt(songID: "prop-song", imageID: pickP.imageId, isPortrait: true)
                XCTAssertEqual(store.songArtCoverID(forLandscape: false), pickP.imageId)
                XCTAssertEqual(store.songArtCoverID(forLandscape: true), landBefore.0)
                XCTAssertEqual(store.songArtImages(forLandscape: true).map(\.imageId), landBefore.1)
            }
        }
    }
}

extension YinqiPropertyTests {

    // MARK: 9. SongArtAnalyzer Ink Contrast, Face Avoidance & Buffer Safety

    func testProperty_SongArtAnalyzer_InkContrastFaceAvoidanceAndBufferSafety() {
        var rng = SeededRNG(seed: 1009)
        let w = 36, h = 72
        for _ in 0..<80 {
            let v = UInt8(rng.int(in: 0...255))
            var px = [UInt8](repeating: 255, count: w * h * 4)
            for i in 0..<(w * h) {
                px[i * 4] = v; px[i * 4 + 1] = v; px[i * 4 + 2] = v
            }
            let prof = SongArtAnalyzer.analyzePixels(rgba: px, width: w, height: h)
            let luma = Double(v) / 255.0
            if luma <= 0.55 { XCTAssertEqual(prof.topSky.ink, .warmWhite); XCTAssertEqual(prof.bottomStage.ink, .warmWhite) }
            if luma >= 0.80 { XCTAssertEqual(prof.topSky.ink, .charcoalInk); XCTAssertEqual(prof.bottomStage.ink, .charcoalInk) }
        }
        let calm = ArtZoneMetrics(busy: 8, luma: 0.2, tint: .warmNight, ink: .warmWhite)
        let topFace = SongArtVisualProfile(
            topSky: calm, bottomStage: calm, leftEdge: calm, rightEdge: calm,
            preferredEdge: .trailing, subjectBox: CGRect(x: 0.10, y: 0.08, width: 0.80, height: 0.30)
        )
        XCTAssertGreaterThan(topFace.quietPenalty(for: .topCenter), topFace.quietPenalty(for: .bottomCenter))
        let botFace = SongArtVisualProfile(
            topSky: calm, bottomStage: calm, leftEdge: calm, rightEdge: calm,
            preferredEdge: .trailing, subjectBox: CGRect(x: 0.10, y: 0.62, width: 0.80, height: 0.28)
        )
        XCTAssertGreaterThan(botFace.quietPenalty(for: .bottomCenter), botFace.quietPenalty(for: .topCenter))
        XCTAssertEqual(SongArtAnalyzer.analyzePixels(rgba: [], width: 36, height: 72), .fallback)
        XCTAssertEqual(SongArtAnalyzer.analyzePixels(rgba: [0, 0, 0, 255], width: 1, height: 1), .fallback)
    }

    // MARK: 10. PlayerDismissDragState Axis Lock & Non-Negative Offset

    #if os(iOS)
    func testProperty_DismissDragState_AxisLockIrreversibleAndNonNegative() {
        var rng = SeededRNG(seed: 1010)
        for _ in 0..<250 {
            var drag = PlayerDismissDragState()
            var lockedIgnored = false
            for _ in 0..<rng.int(in: 1...8) {
                let tr = CGSize(width: rng.double(in: -240...240), height: rng.double(in: -150...350))
                let out = drag.update(translation: tr)
                XCTAssertGreaterThanOrEqual(out, 0)
                XCTAssertGreaterThanOrEqual(drag.offsetY, 0)
                if lockedIgnored {
                    XCTAssertEqual(drag.axis, .ignored, "Horizontal axis lock must stay ignored until reset")
                    XCTAssertEqual(out, 0)
                }
                if drag.axis == .ignored { lockedIgnored = true }
            }
            let didDismiss = drag.finish(
                predictedEndHeight: CGFloat(rng.double(in: -50...500)),
                containerHeight: CGFloat(rng.double(in: 500...1000))
            )
            if lockedIgnored { XCTAssertFalse(didDismiss) }
            drag.reset()
            XCTAssertEqual(drag.axis, .undecided)
            XCTAssertEqual(drag.offsetY, 0)
            XCTAssertFalse(drag.isFinishingDismiss)
        }
    }
    #endif

    // MARK: 11. ArtAutoFade Exhaustive 2^7 Truth Table & 6-Mode Art Richness Protection

    func testProperty_ArtAutoFade_Exhaustive128TruthTable_AndAllArtModesPreserved() {
        #if os(iOS)
        let b = [false, true]
        for a in b { for p in b { for f in b { for o in b { for m in b { for adj in b { for scr in b {
            let expected = a && p && !f && o && !m && !adj && !scr
            XCTAssertEqual(
                ArtAutoFadePolicy.shouldAutoFade(
                    isArtMode: a, isPlaying: p, hasFailure: f, hasOrientationArt: o,
                    hasModalOpen: m, isAdjustingFrame: adj, isScrubbing: scr
                ),
                expected
            )
        }}}}}}}
        #endif
        // 2026-12-06 用户拍板：曲绘歌词仅保留「动态」「竖排」与「隐藏」三态，旧值自动兼容落回动态。
        XCTAssertEqual(ArtLyricStyle.allCases, [.caption, .vertical, .pureArt])
        XCTAssertEqual(ArtLyricStyle(rawValue: "storybook"), .caption)
        XCTAssertEqual(ArtLyricStyle(rawValue: "lettering"), .caption)
        XCTAssertEqual(ArtLyricStyle.caption.nextStyle, .vertical)
        XCTAssertEqual(ArtLyricStyle.vertical.nextStyle, .pureArt)
        XCTAssertEqual(ArtLyricStyle.pureArt.nextStyle, .caption)
        XCTAssertEqual(SongArtDefectTag.allCases.count, 7)
    }

    // MARK: 12. Search, Replay, Lossless Badge & SongMenuSpec (incl. Wave 11 Moments)

    #if os(iOS)
    func testProperty_SearchReplayLosslessAndMenuInvariants() {
        var rng = SeededRNG(seed: 1012)
        for hasContent in [false, true] {
            for synced in [nil, false, true] as [Bool?] {
                let st = ReplayContentState.resolve(hasContent: hasContent, synchronized: synced)
                if hasContent { XCTAssertEqual(st, .content) }
                else if synced == nil { XCTAssertEqual(st, .loading) }
                else if synced == true { XCTAssertEqual(st, .empty) }
                else { XCTAssertEqual(st, .unavailable) }
            }
        }
        for scope in YinqiSearchScope.allCases {
            for state in [OnlineSearchState.loading, .failed, .complete] {
                for hasL in [false, true] {
                    for hasO in [false, true] {
                        let shown = state.showsNoResults(scope: scope, hasLocal: hasL, hasOnline: hasO)
                        if scope != .local && (state == .loading || state == .failed) {
                            XCTAssertFalse(shown, "Must never show empty while \(state)")
                        }
                    }
                }
            }
        }
        let losslessSet: Set<String> = ["flac", "alac"]
        let allSuffixes: [String?] = [nil, "", "flac", "FLAC", "alac", "wav", "mp3", "m4a", "opus"]
        for _ in 0..<150 {
            let n = rng.int(in: 0...6)
            let songs = (0..<n).map { i in makeSong("l\(i)", suffix: rng.pick(allSuffixes)) }
            let expected = !songs.isEmpty && songs.allSatisfy { losslessSet.contains($0.format) }
            XCTAssertEqual(CollectionPage.showsLosslessBadge(for: .album(id: "a1"), songs: songs), expected)
            XCTAssertFalse(CollectionPage.showsLosslessBadge(for: .playlist(id: "p1"), songs: songs))

            let isOnline = rng.bool()
            let s = makeSong(
                isOnline ? "online:netease:99" : "loc-99",
                artist: rng.pick(["ヨルシカ", "米津玄師", ""]),
                albumId: rng.bool() ? "al-9" : nil,
                artistId: rng.bool() ? "ar-9" : nil
            )
            let ctx = SongMenuContext(
                isCurrentPlaying: rng.bool(), hideFavoriteButton: rng.bool(),
                currentAlbumID: rng.bool() ? "al-9" : nil, currentArtistName: rng.bool() ? "ヨルシカ" : nil,
                isPinnedOffline: rng.bool(), showAvoid: rng.bool()
            )
            let actions = SongMenuSpec.groups(for: s, context: ctx).flatMap(\.actions)
            XCTAssertEqual(actions.count, Set(actions).count, "Menu emitted duplicate action!")
            XCTAssertTrue(actions.contains(.momentMore), "Wave 11 momentMore must stay present")
            XCTAssertTrue(actions.contains(.momentCool), "Wave 11 momentCool must stay present")
            if ctx.isCurrentPlaying { XCTAssertFalse(actions.contains(.playNext)); XCTAssertFalse(actions.contains(.appendQueue)) }
            if ctx.hideFavoriteButton { XCTAssertFalse(actions.contains(.toggleFavorite)) }
            if ctx.currentAlbumID == s.albumId, let aid = s.albumId { XCTAssertFalse(actions.contains(.goToAlbum(aid))) }
            if let curA = ctx.currentArtistName, curA.caseInsensitiveCompare(s.artist) == .orderedSame {
                XCTAssertFalse(actions.contains(where: { if case .goToArtist = $0 { return true }; if case .lookupArtist = $0 { return true }; return false }))
            }
        }
    }
    #endif

    // MARK: 13. Router Stack Isolation & Return-to-Player

    @MainActor
    func testProperty_Router_PerTabIsolationAndReturnToPlayer() {
        var rng = SeededRNG(seed: 1013)
        let router = AppRouter()
        var returnCount = 0
        router.onReturnToPlayer = { returnCount += 1 }
        let tabs = AppTab.allCases
        let routes: [AppRoute] = [.album(id: "a1"), .artist(id: "ar1"), .playlist(id: "p1"), .favorites, .downloads]

        for _ in 0..<200 {
            switch rng.int(in: 0...4) {
            case 0:
                let t = rng.pick(tabs)
                let wasSame = router.selectedTab == t
                let wasEmpty = router.path(for: t).isEmpty
                let tokenBefore = router.scrollToTopToken
                router.selectTab(t)
                XCTAssertEqual(router.selectedTab, t)
                if wasSame && !wasEmpty { XCTAssertTrue(router.path(for: t).isEmpty) }
                if wasSame && wasEmpty { XCTAssertEqual(router.scrollToTopToken, tokenBefore + 1) }
            case 1:
                let other = tabs.filter { $0 != router.selectedTab }
                let otherBefore = other.map { router.path(for: $0) }
                router.push(rng.pick(routes))
                XCTAssertEqual(other.map { router.path(for: $0) }, otherBefore, "push mutated another tab's stack!")
            case 2:
                let originTab = router.selectedTab
                let depthBefore = router.path(for: originTab).count
                router.openFromPlayer(rng.pick(routes))
                let before = returnCount
                router.push(.album(id: "deep"))
                let atOneAboveOrigin = Array(router.path(for: originTab).prefix(depthBefore + 1))
                router.setPath(atOneAboveOrigin, for: originTab)
                XCTAssertEqual(returnCount, before, "Premature returnToPlayer while still deeper than origin")
                let atOrigin = Array(router.path(for: originTab).prefix(depthBefore))
                router.setPath(atOrigin, for: originTab)
                XCTAssertEqual(returnCount, before + 1, "Missed returnToPlayer when returning to origin depth")
            default:
                let t = rng.pick(tabs)
                router.setPath([], for: t)
            }
        }
    }
}

extension YinqiPropertyTests {

    // MARK: 14. AudioTrackIntelligence Loudness Ceiling & Finite Beat Pulse

    func testProperty_AudioIntelligence_NoClippingAndFiniteBeatPulse() {
        var rng = SeededRNG(seed: 1014)
        for _ in 0..<250 {
            let lufs = Float(rng.nastyDouble(normal: -70...10))
            let peak = Float(rng.nastyDouble(normal: -20...10))
            let bpm = Float(rng.nastyDouble(normal: 0...300))
            let beats = rng.bool() ? (0..<rng.int(in: 0...20)).map { Double($0) * 0.5 } : []
            let intel = AudioTrackIntelligence(
                songID: "a", integratedLUFS: lufs, peakDB: peak,
                bpm: bpm, beatSeconds: beats, outroStartSeconds: nil
            )
            if let g = intel.normalizationGain {
                XCTAssertTrue(g.isFinite && g >= 0.25 && g <= 1.0)
            }
            let pulse = intel.beatPulse(at: rng.nastyDouble(normal: -10...500))
            XCTAssertTrue(pulse.isFinite && pulse >= 0 && pulse <= 1, "beatPulse returned invalid \(pulse)")
        }
    }

    // MARK: 15. Live Activity Finite TimerRange & Progress

    #if os(iOS)
    func testProperty_LiveActivity_FiniteTimerRangeAndProgress() {
        var rng = SeededRNG(seed: 1015)
        let now = Date(timeIntervalSince1970: 1_750_000_000)
        for _ in 0..<250 {
            let state = YinqiLiveActivityAttributes.ContentState(
                songID: "s", songTitle: "T", artist: "A", lyricText: "", lyricSub: nil, nextLyricText: nil,
                isPlaying: rng.bool(), isFavorite: false,
                durationSeconds: rng.nastyDouble(normal: -10...600),
                positionSeconds: rng.nastyDouble(normal: -10...700),
                updatedAt: now, coverVersion: 1,
                primaryColor: .fallbackPrimary, secondaryColor: .fallbackSecondary, accentColor: .fallbackAccent
            )
            let p = state.staticProgress
            XCTAssertTrue(p.isFinite && p >= 0 && p <= 1, "staticProgress returned \(p)")
            if let range = state.liveTimerRange {
                XCTAssertTrue(state.isPlaying && state.durationSeconds.isFinite && state.durationSeconds > 1.0)
                XCTAssertEqual(range.upperBound.timeIntervalSince(range.lowerBound), state.durationSeconds, accuracy: 1e-4)
                XCTAssertLessThanOrEqual(range.lowerBound, now)
                XCTAssertGreaterThanOrEqual(range.upperBound, now)
            }
        }
    }
    #endif

    // MARK: 16. Brought Status Filter, GRDB Playlist Duplicates & HomeSnapshot Batch Covers

    func testProperty_BroughtFilterAndHomeSnapshotPlaylistCovers() throws {
        var rng = SeededRNG(seed: 1016)
        let hidden = ["withdrawn", "WITHDRAWN", "refused", "Refused", "failed", "FAILED"]
        let visible = ["in_library", "queued", "recommended", "pending"]
        for _ in 0..<60 {
            var itemsJSON: [String] = []
            var expectedVisible = 0
            for i in 0..<rng.int(in: 1...10) {
                let hide = rng.bool()
                let st = hide ? rng.pick(hidden) : rng.pick(visible)
                if !hide { expectedVisible += 1 }
                itemsJSON.append(#"{"id":\#(i),"ref":"netease:\#(i)","title":"T","artist":"A","why":"W","status":"\#(st)"}"#)
            }
            let payload = #"{"on":true,"available":true,"left":1,"songs":[\#(itemsJSON.joined(separator: ","))]}"#
            let decoded = try JSONDecoder().decode(BroughtResponse.self, from: Data(payload.utf8))
            XCTAssertEqual(decoded.songs.count, expectedVisible)
        }

        let db = try LibraryDatabase()
        let pool = (0..<5).map { makeSong("p\($0)", coverArt: "cov-\($0)") }
        for _ in 0..<30 {
            let ids = (0..<rng.int(in: 0...15)).map { _ in rng.pick(pool).id }
            try db.replaceCatalog(CatalogSnapshot(
                version: "v", songs: pool, albums: [], artists: [],
                playlists: [Playlist(id: "pl", name: "Dup", songCount: ids.count, duration: 0, coverArt: nil, comment: nil, songIds: ids)]
            ))
            let entries = db.playlistEntries("pl")
            XCTAssertEqual(entries.map(\.position), Array(0..<ids.count))
            XCTAssertEqual(entries.map(\.song.id), ids)
            let home = db.readHomeSnapshot()
            if let firstID = ids.first, let expectedCov = pool.first(where: { $0.id == firstID })?.resolvedCoverID {
                XCTAssertEqual(home.playlistCovers["pl"], expectedCov)
            } else {
                XCTAssertNil(home.playlistCovers["pl"])
            }
        }
    }

    // MARK: 17. Concurrency Eventual Consistency: Serialized FIFO Star Sync + Stale Catalog Protection

    @MainActor
    func testConcurrency_RapidFavoriteDoubleTap_SerializesFIFOAndConvergesWithServer() async throws {
        let db = try LibraryDatabase()
        let s1 = makeSong("fav-race-1", starred: false)
        try db.replaceCatalog(CatalogSnapshot(version: "v1", songs: [s1], albums: [], artists: [], playlists: []))
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        XCTAssertFalse(store.isStarred(s1))

        // Tap 1: star ON
        XCTAssertTrue(store.enqueueLocalFavoriteForTest(s1))
        XCTAssertTrue(store.isStarred(s1))

        var serverLog: [Bool] = []
        var didTriggerSecondTap = false
        await store.drainStarSyncLoop(songID: s1.id) { _, desired in
            serverLog.append(desired)
            if !didTriggerSecondTap {
                didTriggerSecondTap = true
                // Tap 2 arrives while Tap 1 is in-flight!
                XCTAssertFalse(store.enqueueLocalFavoriteForTest(s1))
            }
        }
        // Strict FIFO: server received true THEN false -> client & server converge on false!
        XCTAssertEqual(serverLog, [true, false])
        XCTAssertFalse(store.isStarred(s1))
    }

    @MainActor
    func testConcurrency_StaleCatalogSync_PreservesPostSyncCommitAndNeverResurrectsRollback() async throws {
        let db = try LibraryDatabase()
        let s1 = makeSong("sync-race-1", starred: false)
        let s2 = makeSong("sync-race-2", starred: false)
        let staleServerSnapshot = CatalogSnapshot(version: "v2", songs: [s1, s2], albums: [], artists: [], playlists: [])
        try db.replaceCatalog(staleServerSnapshot)
        let store = YinqiStore(database: db, enableNetworkMonitor: false)

        // syncCatalog starts at t0 (captures clock BEFORE user taps)
        let syncStartClock = store.currentStarMutationClockForTest
        let homeFromOlderSnapshot = try await db.replaceCatalogAsync(staleServerSnapshot)

        // Case A: User toggles s1 ON and server SUCCEEDS before stale catalog lands
        XCTAssertTrue(store.enqueueLocalFavoriteForTest(s1))
        await store.drainStarSyncLoop(songID: s1.id) { _, _ in }
        XCTAssertTrue(store.isStarred(s1))

        // Case B: User toggles s2 ON and server FAILS (rolls back to false) before stale catalog lands
        XCTAssertTrue(store.enqueueLocalFavoriteForTest(s2))
        await store.drainStarSyncLoop(songID: s2.id) { _, _ in throw MusicHTTPError.status(503) }
        XCTAssertFalse(store.isStarred(s2))

        // Older snapshot from t0 lands on MainActor:
        // s1 MUST stay starred (commit clock > syncStartClock), s2 MUST stay unstarred!
        store.applyHomeSnapshot(homeFromOlderSnapshot, syncStartedAtClock: syncStartClock)
        XCTAssertTrue(store.isStarred(s1), "Stale catalog snapshot wiped a succeeded favorite!")
        XCTAssertFalse(store.isStarred(s2), "Stale catalog snapshot resurrected a rolled-back favorite!")
    }

    // MARK: 18. Concurrency Counterexample: AudioCache Cancellation Never Pollutes failedDownloads

    @MainActor
    func testConcurrency_AudioCache_CancellationNeverPollutesFailedDownloads_RealFailureRetries() async throws {
        let db = try LibraryDatabase()
        let dir = FileManager.default.temporaryDirectory.appending(component: "yinqi-cancel-test-\(UUID())")
        defer { try? FileManager.default.removeItem(at: dir) }
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)

        var shouldThrowCancel = true
        let cache = AudioCacheManager(
            db: db,
            directory: dir,
            resolveTarget: { _, _ in
                if shouldThrowCancel {
                    throw URLError(.cancelled)
                }
                throw MusicHTTPError.status(503)
            },
            fetchFile: { _ in throw MusicHTTPError.invalidResponse }
        )
        cache.wifiOnlyDownloads = false
        cache.updateNetwork(.wifi)

        let sCancel = makeSong("cancel-1")
        cache.pinDownloads([sCancel])
        try await Task.sleep(for: .milliseconds(80))
        XCTAssertTrue(cache.failedDownloads.isEmpty, "URLError(.cancelled) polluted failedDownloads!")

        shouldThrowCancel = false
        let sFail = makeSong("fail-1")
        cache.pinDownloads([sFail])
        try await Task.sleep(for: .milliseconds(80))
        XCTAssertEqual(cache.failedDownloads.map(\.id), ["fail-1"], "Genuine 503 failure should surface in failedDownloads")

        cache.removeDownload(songID: "fail-1")
        XCTAssertTrue(cache.failedDownloads.isEmpty, "removeDownload must clear failedDownloads entry")
    }

    // MARK: 19. Player Track-Switch Artwork Isolation & Zero Stale Cover Flash

    @MainActor
    func testPlayer_TrackSwitchWithDifferentCoverID_ClearsStaleArtworkImmediately() throws {
        let suite = "YinqiProp.Artwork.\(UUID())"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let logDir = FileManager.default.temporaryDirectory.appending(component: UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: logDir) }

        let player = MusicPlayer(
            storage: PlaybackStorage(defaults: defaults),
            log: ProbeLog(directory: logDir),
            integrateWithSystem: false,
            initialSignedIn: true,
            resolve: { _, _ in throw MusicHTTPError.invalidResponse },
            cover: { _ in nil },
            onUnauthorized: {}
        )
        let s1 = makeSong("art-1", coverArt: "cov-A")
        let s2 = makeSong("art-2", coverArt: "cov-B")
        let fakeImg = PlatformGraphics.renderImage(size: CGSize(width: 8, height: 8)) { ctx in
            ctx.setFillColor(CGColor(red: 1, green: 0, blue: 0, alpha: 1))
            ctx.fill(CGRect(x: 0, y: 0, width: 8, height: 8))
        }
        player.replaceQueue([s1, s2], at: 0)
        player.setDemoArtwork(fakeImg)
        XCTAssertNotNil(player.artwork)

        // Switching to a track with a different coverID without memory cache hit MUST clear stale artwork immediately
        player.jumpToQueueIndex(1)
        XCTAssertNil(player.artwork, "Stale previous artwork survived track switch!")
    }

    // MARK: 20. Online Prewarm TTL Dedup, Offline Song Art LRU & Story Auto-Selection

    @MainActor
    func testUXWave1_OnlinePrewarmDedupOfflineSongArtLRUAndStoryAutoActivation() throws {
        let db = try LibraryDatabase()
        let store = YinqiStore(database: db, enableNetworkMonitor: false)

        // 1) Prewarm picks only online tracks, respects maxCount=2, deduplicates within 300s TTL, and re-arms after expiry
        let t0 = Date(timeIntervalSince1970: 1_700_000_000)
        let mixed = [
            makeSong("local-1"),
            makeSong("online:netease:1001"),
            makeSong("online:netease:1002"),
            makeSong("online:netease:1003")
        ]
        let first = store.collectOnlineIDsToPrewarm(from: mixed, now: t0, ttlSeconds: 300, maxCount: 2)
        XCTAssertEqual(first, ["online:netease:1001", "online:netease:1002"])

        let withinTTL = store.collectOnlineIDsToPrewarm(from: mixed, now: t0.addingTimeInterval(120), ttlSeconds: 300, maxCount: 2)
        XCTAssertEqual(withinTTL, ["online:netease:1003"])

        let afterTTL = store.collectOnlineIDsToPrewarm(from: mixed, now: t0.addingTimeInterval(305), ttlSeconds: 300, maxCount: 2)
        XCTAssertEqual(afterTTL, ["online:netease:1001", "online:netease:1002"])

        // 2) Offline Song Art LRU cache persists across YinqiStore reloads & restores offline
        let artImg = SongArtImage(imageId: 8801, url: "/api/atelier/images/8801/image", width: 852, height: 1846, orientation: "portrait", styleLabel: "胶片水彩")
        store.saveSongArtOfflineCache(songID: "s-off", images: [artImg], coverImageId: 8801, landscapeCoverImageId: nil, portraitCoverImageId: 8801, now: t0)
        let reloaded = YinqiStore(database: db, enableNetworkMonitor: false)
        reloaded.player.updateNetwork(.offline)
        reloaded.loadSongArt(for: makeSong("s-off"))
        XCTAssertEqual(reloaded.currentPortraitSongArtImages.map(\.imageId), [8801])

        // 3) Loading ready multi-scene stories must NEVER auto-enter story mode; only explicit selection activates it and exit persists
        let readyScene = SongArtStoryScene(id: 1, sceneNo: 1, startMs: 0, endMs: 40_000, imageId: 9901, url: "/api/atelier/images/9901/image", status: .ready)
        let story = SongArtStory(id: 77, songId: "s-story", orientation: "portrait", sceneCount: 3, status: .ready, readyCount: 1, scenes: [readyScene])
        store.currentSongArtSongID = "s-story"
        XCTAssertTrue(store.applySongArtStories([story], forSongID: "s-story", orientation: .portrait))
        XCTAssertNil(store.activeStoryIDBySong["s-story"], "Story mode must never auto-activate on story load")

        store.selectActiveStory(77, forSong: "s-story")
        XCTAssertEqual(store.activeStoryIDBySong["s-story"], 77)

        store.selectActiveStory(nil, forSong: "s-story")
        XCTAssertNil(store.activeStoryIDBySong["s-story"])
        XCTAssertTrue(store.applySongArtStories([story], forSongID: "s-story", orientation: .portrait))
        XCTAssertNil(store.activeStoryIDBySong["s-story"], "Exited story must stay exited on next refresh")

        let reloadedStoryStore = YinqiStore(database: db, enableNetworkMonitor: false)
        reloadedStoryStore.currentSongArtSongID = "s-story"
        XCTAssertTrue(reloadedStoryStore.applySongArtStories([story], forSongID: "s-story", orientation: .portrait))
        XCTAssertNil(reloadedStoryStore.activeStoryIDBySong["s-story"], "Reloaded store must stay in single-art mode")
    }

    // MARK: 21. Wave 12 Lyric-Moment Idea Per-Slot Locks & Postcard Renderer

    @MainActor
    func testUXWave2_LyricMomentIdeaSlotLocksAndPostcardRenderer() {
        let lyrics = [
            "花鳥風月 移りゆく季節の中で",
            "変わらない光を胸に抱きしめて",
            "遠く離れても声は届くから"
        ]
        let song = Song(id: "s-lyric", title: "花鳥風月", artist: "SEKAI NO OWARI", album: "ENTERTAINMENT")
        let initial = SongArtIdeaGenerator.generate(
            kind: .lyric,
            catalog: .fallbackDemo,
            styleCatalog: SongArtStyleFamily.allDefaultCatalog,
            song: song,
            lyricLines: lyrics
        )
        XCTAssertEqual(initial.kind, .lyric)
        XCTAssertFalse(initial.isBlindMystery)
        XCTAssertTrue(lyrics.contains { initial.prompt.contains($0) })

        // Lock roles + style while rerolling premise 40 times: locked slots NEVER drift
        let locks = SongArtIdeaLocks(roles: true, style: true, premise: false)
        for _ in 0..<40 {
            let next = SongArtIdeaGenerator.generate(
                kind: .lyric,
                catalog: .fallbackDemo,
                styleCatalog: SongArtStyleFamily.allDefaultCatalog,
                song: song,
                lyricLines: lyrics,
                previous: initial,
                locks: locks,
                excludingPrompt: initial.prompt
            )
            XCTAssertEqual(next.roles, initial.roles)
            XCTAssertEqual(next.styleKey, initial.styleKey)
            XCTAssertEqual(next.styleLabel, initial.styleLabel)
        }

        // Lyric postcard renders crisp Full HD portrait image even without network backdrop
        let postcard = LyricPostcardRenderer.render(
            lyric: "花鳥風月 移りゆく季節の中で",
            translation: "花鸟风月 在流转的四季之中",
            title: "花鳥風月",
            artist: "SEKAI NO OWARI",
            backdrop: nil,
            palette: .fallback
        )
        XCTAssertNotNil(postcard)
        if let cg = postcard?.cgImageCompat {
            XCTAssertEqual(cg.width, 1080)
            XCTAssertEqual(cg.height, 1920)
        }
    }

    // MARK: 22. LibraryDatabase Playlist Membership, Offline Playable & Forgotten Favorites

    func testUXWave2_LibraryDatabaseMembershipOfflineAndForgottenFavorites() throws {
        let db = try LibraryDatabase()
        let s1 = Song(id: "fav-old", title: "Old Gem", artist: "A", album: "Alb", starred: true, playCount: 42)
        let s2 = Song(id: "fav-recent", title: "Recent Hit", artist: "B", album: "Alb", starred: true, playCount: 80)
        let s3 = Song(id: "high-play-old", title: "Deep Cut", artist: "C", album: "Alb", starred: false, playCount: 12)
        let s4 = Song(id: "low-play", title: "New Track", artist: "D", album: "Alb", starred: false, playCount: 1)
        let pl1 = Playlist(id: "p1", name: "深夜", songCount: 2, duration: 400, coverArt: nil, comment: "", songIds: ["fav-old", "fav-recent"])
        let pl2 = Playlist(id: "p2", name: "晨跑", songCount: 1, duration: 200, coverArt: nil, comment: "", songIds: ["fav-recent"])
        try db.replaceCatalog(CatalogSnapshot(version: "v-ux2", songs: [s1, s2, s3, s4], albums: [], artists: [], playlists: [pl1, pl2]))

        XCTAssertEqual(db.playlistIDs(containing: "fav-recent"), Set(["p1", "p2"]))
        XCTAssertEqual(db.playlistIDs(containing: "fav-old"), Set(["p1"]))
        XCTAssertTrue(db.playlistIDs(containing: "low-play").isEmpty)

        // Forgotten favorites excludes recent IDs and never surfaces low-play non-starred songs
        let forgotten = db.forgottenFavoriteCandidates(excluding: ["fav-recent"], limit: 10)
        XCTAssertEqual(forgotten.map(\.id), ["fav-old", "high-play-old"])

        #if os(iOS)
        // Online song menu includes addToPlaylist (auto-ingest + playlist wait)
        let onlineSong = makeSong("online:netease:999")
        let onlineActions = SongMenuSpec.groups(for: onlineSong, context: SongMenuContext()).flatMap(\.actions)
        XCTAssertTrue(onlineActions.contains(.addToPlaylist))
        XCTAssertEqual(Set(onlineActions).count, onlineActions.count)
        #endif
    }

    // MARK: 23. Stage 1 P0 Regression: NowPlayingView Stack Depth & Real 3-Mode Rendering

    #if os(iOS)
    @MainActor
    func testP0_NowPlayingViewTypeDepthAndAllModesRenderWithoutStackOverflow() throws {
        let bodyTypeName = String(reflecting: NowPlayingView.Body.self)
        XCTAssertLessThan(
            bodyTypeName.count,
            4000,
            "NowPlayingView.Body generic metadata length (\(bodyTypeName.count)) risks overflowing iOS 1MB main thread stack"
        )
        let coverBodyTypeName = String(reflecting: NowPlayingCoverModeView.Body.self)
        XCTAssertLessThan(
            coverBodyTypeName.count,
            4000,
            "NowPlayingCoverModeView.Body generic metadata length (\(coverBodyTypeName.count)) risks overflowing iOS 1MB main thread stack"
        )
        let landscapeBodyTypeName = String(reflecting: NowPlayingLandscapeSplitView.Body.self)
        XCTAssertLessThan(
            landscapeBodyTypeName.count,
            4000,
            "NowPlayingLandscapeSplitView.Body generic metadata length (\(landscapeBodyTypeName.count)) risks overflowing iOS 1MB main thread stack"
        )

        let db = try LibraryDatabase()
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        store.activateDemoData()

        for mode in [PlayerDisplayMode.cover, PlayerDisplayMode.lyrics, PlayerDisplayMode.art] {
            store.preferredPlayerMode = mode
            let host = UIHostingController(rootView: NowPlayingView(store: store) {})
            host.loadViewIfNeeded()
            host.view.frame = CGRect(x: 0, y: 0, width: 393, height: 852)
            host.view.setNeedsLayout()
            host.view.layoutIfNeeded()
            XCTAssertGreaterThan(host.view.bounds.height, 0, "Mode \(mode) failed to lay out")
        }
    }

    // MARK: 24. Stage 1 P0 Regression: PinPixMasonryLayoutEngine Geometry & O(1) Bucket Invariants

    func testP0_PinPixMasonryLayoutEngine_BoundsAndBucketQueriesMatchLinearScan() {
        var rng = SeededRNG(seed: 20261206)
        let aspects: [CGFloat] = [9.0 / 19.5, 2.0 / 3.0, 3.0 / 4.0, 1.0, 3.0 / 2.0, 16.0 / 9.0]
        let specs: [(id: Int, aspectRatio: CGFloat)] = (1...300).map { id in
            (id: id, aspectRatio: rng.pick(aspects))
        }

        var engine = PinPixMasonryLayoutEngine(columns: 3, spacing: 4, horizontalInset: 8, bucketHeight: 600)
        engine.compute(specs: specs, containerWidth: 393, topPadding: 0)

        XCTAssertEqual(engine.items.count, 300)
        for item in engine.items {
            XCTAssertGreaterThanOrEqual(item.frame.minX, 8 - 0.01)
            XCTAssertLessThanOrEqual(item.frame.maxX, 385 + 0.01)
            XCTAssertGreaterThan(item.frame.width, 80)
            XCTAssertGreaterThan(item.frame.height, 0)
            XCTAssertLessThanOrEqual(item.frame.maxY, engine.contentSize.height + 0.01)
        }

        // Verify bucket spatial index matches exhaustive linear scan for 50 random viewports.
        for _ in 0..<50 {
            let y = CGFloat(rng.double(in: -100...Double(engine.contentSize.height + 100)))
            let h = CGFloat(rng.double(in: 50...1400))
            let rect = CGRect(x: 0, y: y, width: 393, height: h)
            let fast = engine.visibleIndices(in: rect)
            let exact = (0..<engine.items.count).filter { engine.items[$0].frame.intersects(rect) }
            XCTAssertEqual(fast, exact, "Bucket query mismatch for viewport \(rect)")
        }
    }
    #endif

    // MARK: 25. Stage 2 Combinatorial UX Invariants

    func testStage2_MemoryPlaqueDecodeAndTasteHelpers() throws {
        let json = """
        {
          "ok": true,
          "song_id": "s1",
          "plays": 9,
          "finished": 7,
          "first_played": "2026-09-01",
          "last_played": "2026-12-06",
          "band": "深夜",
          "whisper": "「副歌一进就清醒了」",
          "notes": [{"id": 12, "quote": "副歌一进就清醒了", "created_at": "2026-12-05T23:10:00Z"}],
          "day_echoes": [{"date": "2026-11-28", "plays": 4, "place": "下北泽 SHELTER", "summary": "Livehouse 散步归途"}],
          "lore_facts": ["收录于2022年同名专辑"]
        }
        """.data(using: .utf8)!
        let decoded = try JSONDecoder().decode(SongMemoryResponse.self, from: json)
        XCTAssertEqual(decoded.songId, "s1")
        XCTAssertEqual(decoded.plays, 9)
        XCTAssertEqual(decoded.finished, 7)
        XCTAssertEqual(decoded.band, "深夜")
        XCTAssertEqual(decoded.notes.first?.quote, "副歌一进就清醒了")
        XCTAssertEqual(decoded.dayEchoes.first?.place, "下北泽 SHELTER")
        XCTAssertEqual(decoded.loreFacts, ["收录于2022年同名专辑"])

        // quickStyleChoices favors favoriteStyles first, skips unknown/demoted legacy styles (nihonga), dedups, and falls back to film/bonnard
        let q1 = SongArtStyleFamily.quickStyleChoices(
            favoriteStyles: ["shinhanga", "unknown_x", "shinhanga", "nihonga", "xilmo"],
            catalog: SongArtStyleFamily.allDefaultCatalog,
            limit: 2
        )
        XCTAssertEqual(q1.map(\.key), ["shinhanga", "xilmo"])

        let qFallback = SongArtStyleFamily.quickStyleChoices(
            favoriteStyles: ["invalid"],
            catalog: [],
            limit: 2
        )
        XCTAssertEqual(qFallback.map(\.key), ["film", "bonnard"])

        // MusicTasteResponse.timeBandSubtitle across all 4 bands + empty case
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = TimeZone(secondsFromGMT: 0)!
        let taste = MusicTasteResponse(byTime: [
            "深夜": ["ヨルシカ", "未来古代楽団", "花譜"],
            "早上": ["結束バンド"],
            "下午": ["SEKAI NO OWARI", "羊文学"],
            "晚上": ["ずっと真夜中でいいのに。"]
        ])
        let compsCases: [(Int, String)] = [
            (2, "深夜常听 · ヨルシカ / 未来古代楽団"),
            (8, "早上常听 · 結束バンド"),
            (14, "下午常听 · SEKAI NO OWARI / 羊文学"),
            (21, "晚上常听 · ずっと真夜中でいいのに。")
        ]
        for (hour, expected) in compsCases {
            let dt = cal.date(from: DateComponents(year: 2026, month: 12, day: 6, hour: hour))!
            XCTAssertEqual(taste.timeBandSubtitle(for: dt, calendar: cal), expected)
        }
        XCTAssertNil(MusicTasteResponse(byTime: [:]).timeBandSubtitle(for: Date(), calendar: cal))
    }

    @MainActor
    func testStage2_StoryAnchorPayloadAlbumAmbientSafetyAndDemoNotes() async throws {
        let song = Song(id: "so1", title: "青春", artist: "結束バンド", album: "結束バンド", duration: 240, albumId: "al-1")
        let payloadWithAnchor = MusicHTTP.makeStoryCreatePayload(
            song: song,
            orientation: "portrait",
            narrativeMode: .film,
            styleKey: "nihonga",
            sceneCount: 4,
            anchorImageID: 777
        )
        XCTAssertEqual(payloadWithAnchor["anchor_image_id"] as? Int, 777)
        XCTAssertEqual(payloadWithAnchor["dialogue_mode"] as? String, "none")

        let payloadNoAnchor = MusicHTTP.makeStoryCreatePayload(song: song)
        XCTAssertNil(payloadNoAnchor["anchor_image_id"])
        XCTAssertEqual(payloadNoAnchor["dialogue_mode"] as? String, "none")

        let db = try LibraryDatabase()
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        store.activateDemoData()
        // Ambient fallback only applies when own orientation art is absent
        let ambPort = SongArtImage(imageId: 888, url: "/a.png", orientation: "portrait", isAlbumAmbient: true)
        let ownPort = SongArtImage(imageId: 889, url: "/b.png", orientation: "portrait")
        store.applySongArtResponse(SongArtImagesResponse(
            ok: true,
            images: [],
            albumAmbientPortrait: ambPort,
            albumAmbientLandscape: nil
        ))
        XCTAssertEqual(store.albumAmbientArt(forLandscape: false)?.imageId, 888)
        XCTAssertNil(store.albumAmbientArt(forLandscape: true))

        store.applySongArtResponse(SongArtImagesResponse(
            ok: true,
            images: [ownPort],
            albumAmbientPortrait: ambPort
        ))
        XCTAssertNil(store.albumAmbientArt(forLandscape: false), "Own art must strictly shadow ambient art")

        // Demo note save updates LRU + whisper immediately
        let ok = await store.saveSongMemoryNote(for: song, quote: "下北泽现场感太强了")
        XCTAssertTrue(ok)
        XCTAssertEqual(store.songMemory(for: "so1")?.notes.first?.quote, "下北泽现场感太强了")
        XCTAssertEqual(store.songMemory(for: "so1")?.whisper, "「下北泽现场感太强了」")

        // Persistent session ID must always be lowercase 36-char UUID
        let sid = store.persistentMusicSessionID
        XCTAssertEqual(sid.count, 36)
        XCTAssertEqual(sid, sid.lowercased())
        XCTAssertNotNil(UUID(uuidString: sid))
    }

    @MainActor
    func testRetryFailedStoryPreservesMetadataAndActivatesReplacementWithoutAutoEnterOnLoad() async throws {
        let db = try LibraryDatabase()
        let store = YinqiStore(database: db, enableNetworkMonitor: false)
        store.activateDemoData()
        guard let song = store.player.current else {
            XCTFail("Expected demo song")
            return
        }
        store.currentSongArtSongID = song.id

        let failedStory = SongArtStory(
            id: 7771,
            songId: song.id,
            title: song.title,
            artist: song.artist,
            orientation: "portrait",
            narrativeMode: .film,
            narrativeLabel: "短篇电影",
            styleKey: "watercolor",
            storyTitle: "失败样本",
            sceneCount: 4,
            durationMs: 210_000,
            status: .failed,
            error: "导演文字模型响应超时",
            userNote: "雨夜天台",
            readyCount: 0,
            scenes: []
        )

        // Loading a failed story alone must NOT auto-enter story mode
        store.selectActiveStory(nil, forSong: song.id)
        store.applySongArtStories([failedStory], forSongID: song.id, orientation: .portrait)
        XCTAssertNil(store.activeStory(forLandscape: false), "Applying failed story must never auto-enter story mode")
        XCTAssertFalse(failedStory.canRedraw(sceneNo: 1), "Empty failed story has no scene 1 to redraw")

        // Explicit retry creates and activates replacement story preserving metadata
        let retried = await store.retryFailedStory(failedStory)
        XCTAssertNotNil(retried)
        XCTAssertEqual(retried?.songId, song.id)
        XCTAssertEqual(retried?.narrativeMode, .film)
        XCTAssertEqual(retried?.sceneCount, 4)
        XCTAssertEqual(retried?.styleKey, "watercolor")
        XCTAssertEqual(retried?.userNote, "雨夜天台")
        XCTAssertEqual(store.activeStory(forLandscape: false)?.id, retried?.id)

        // Explicit exit clears active story and records dismissal
        store.selectActiveStory(nil, forSong: song.id)
        XCTAssertNil(store.activeStory(forLandscape: false))
        XCTAssertTrue(store.dismissedStorySongIDs.contains(song.id))
    }
}
