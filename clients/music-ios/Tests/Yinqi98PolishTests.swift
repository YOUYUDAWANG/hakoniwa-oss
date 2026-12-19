import Foundation
import Network
import XCTest
#if os(macOS)
import CoreAudio
#endif
@testable import Yinqi

final class Yinqi98PolishTests: XCTestCase {

    // MARK: - 1. LocalAudioCacheProxy: Shared URLSession, Persistent FileHandle & Partial-Hit Local Serving

    func testLocalAudioCacheProxyReusesSingleSessionAndPersistentFileHandleAndServesPartialHit() async throws {
        // 16 KB synthetic FLAC-like payload (starts with fLaC magic so any sniffer recognizes it too).
        var payload = Data([0x66, 0x4C, 0x61, 0x43])
        payload.append(Data((4..<16_384).map { UInt8(($0 &* 31 + 7) & 0xFF) }))

        let dir = FileManager.default.temporaryDirectory.appending(component: "YinqiProxy98-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }

        let upstreamQueue = DispatchQueue(label: "test.upstream.yinqi98")
        let params = NWParameters.tcp
        params.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: .any)
        let upstreamListener = try NWListener(using: params)

        final class UpstreamRecorder: @unchecked Sendable {
            private let lock = NSLock()
            var ranges: [(start: Int, end: Int)] = []
            func record(start: Int, end: Int) {
                lock.lock()
                ranges.append((start, end))
                lock.unlock()
            }
            func snapshot() -> [(start: Int, end: Int)] {
                lock.lock()
                defer { lock.unlock() }
                return ranges
            }
        }
        let recorder = UpstreamRecorder()

        let listenerReady = expectation(description: "upstream listener ready")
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
                recorder.record(start: start, end: end)
                let slice = payload[start...end]
                let statusLine = parsed?.hasRange == true ? "HTTP/1.1 206 Partial Content" : "HTTP/1.1 200 OK"
                var resp = "\(statusLine)\r\nContent-Type: audio/flac\r\nContent-Length: \(slice.count)\r\nAccept-Ranges: bytes\r\n"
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
        XCTAssertEqual(proxy.upstreamSessionCreateCount, 1, "Proxy must allocate exactly one shared URLSession")
        let initialSessionID = ObjectIdentifier(proxy.sharedUpstreamSession)

        let committed = expectation(description: "proxy commits completed partial-hit file")
        var committedBytes = 0
        let song = Song(id: "p98-flac", title: "PartialHit", artist: "A", album: "Al", suffix: "flac")
        let upstreamTarget = StreamTarget(
            url: URL(string: "http://127.0.0.1:\(upstreamPort)/track.flac")!,
            source: .direct, variant: .original, profile: .ios, resolutionMS: 3, isMP4Indexed: false, mimeType: "audio/flac"
        )
        let proxied = try XCTUnwrap(proxy.proxyTarget(for: song, upstream: upstreamTarget) { partURL, _, _, _ in
            committedBytes = (try? Data(contentsOf: partURL).count) ?? 0
            try? FileManager.default.removeItem(at: partURL)
            committed.fulfill()
        })

        // 1st request: fetch only the first 12 KB (0...12287), leaving the final 4 KB missing.
        var prefixReq = URLRequest(url: proxied.url)
        prefixReq.setValue("bytes=0-12287", forHTTPHeaderField: "Range")
        let (prefixData, prefixResp) = try await URLSession.shared.data(for: prefixReq)
        XCTAssertEqual((prefixResp as? HTTPURLResponse)?.statusCode, 206)
        XCTAssertEqual(prefixData, payload[0...12287])

        // 2nd request: request the ENTIRE file (0...16383).
        // Because 0..<12288 is already cached, proxy MUST serve 0..<12288 from disk and fetch ONLY bytes=12288-16383 from upstream!
        var fullRangeReq = URLRequest(url: proxied.url)
        fullRangeReq.setValue("bytes=0-16383", forHTTPHeaderField: "Range")
        let (stitchedData, stitchedResp) = try await URLSession.shared.data(for: fullRangeReq)
        XCTAssertEqual((stitchedResp as? HTTPURLResponse)?.statusCode, 206)
        XCTAssertEqual(stitchedData, payload, "Stitched local prefix + upstream tail must match payload byte-for-byte")

        await fulfillment(of: [committed], timeout: 3.0)
        XCTAssertEqual(committedBytes, payload.count)

        let recordedRanges = recorder.snapshot()
        XCTAssertEqual(recordedRanges.count, 2)
        XCTAssertEqual(recordedRanges[0].start, 0)
        XCTAssertEqual(recordedRanges[0].end, 12287)
        XCTAssertEqual(recordedRanges[1].start, 12288, "Partial hit must NOT re-download cached prefix [0..<12288]")
        XCTAssertEqual(recordedRanges[1].end, 16383)

        // Verify shared URLSession identity remained identical and write FileHandle was opened only once!
        XCTAssertEqual(ObjectIdentifier(proxy.sharedUpstreamSession), initialSessionID)
        XCTAssertEqual(proxy.upstreamSessionCreateCount, 1)
        let entry = try XCTUnwrap(proxy.streamEntry(forSongID: song.id))
        XCTAssertEqual(entry.writeHandleOpenCount, 1, "Persistent write FileHandle must be opened once across all chunks")
    }

    func testStreamEntryPersistentWriteHandleAcrossManyChunksAndConcurrentRead() async throws {
        let dir = FileManager.default.temporaryDirectory.appending(component: "YinqiEntry98-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let partURL = dir.appending(component: "test.flac.part")
        let song = Song(id: "fh-1", title: "Chunks", artist: "A", album: "Al", suffix: "flac")
        let target = StreamTarget(
            url: URL(string: "http://127.0.0.1:9999/a.flac")!,
            source: .direct, variant: .original, profile: .ios, resolutionMS: 1
        )

        let committed = expectation(description: "async commit finishes on background utility queue")
        var committedDataCount = 0
        var committedOnMainThread = true
        let entry = LocalAudioCacheProxy.StreamEntry(
            token: "tok",
            song: song,
            upstream: target,
            partURL: partURL
        ) { copyURL, _, _, _ in
            committedOnMainThread = Thread.isMainThread
            committedDataCount = (try? Data(contentsOf: copyURL).count) ?? 0
            try? FileManager.default.removeItem(at: copyURL)
            committed.fulfill()
        }
        entry.updateMetadata(totalLength: 64 * 1024, contentType: "audio/flac")

        // Write 64 separate 1 KB chunks.
        for i in 0..<64 {
            let chunk = Data(repeating: UInt8(i & 0xFF), count: 1024)
            entry.writeChunk(chunk, at: Int64(i * 1024))
            // Interleaved readLocal must succeed cleanly while writeHandle is open.
            let readBack = entry.readLocal(start: Int64(i * 1024), length: 16)
            XCTAssertEqual(readBack, Data(repeating: UInt8(i & 0xFF), count: 16))
        }

        await fulfillment(of: [committed], timeout: 3.0)
        XCTAssertEqual(entry.writeHandleOpenCount, 1, "64 chunk writes must reuse a single FileHandle")
        XCTAssertEqual(committedDataCount, 64 * 1024)
        XCTAssertFalse(committedOnMainThread, "Commit copy must execute off the main thread")
    }

    // MARK: - 2. AudioCacheManager: Multi-Song Protection & Readable Failure Reasons

    @MainActor
    func testAudioCacheManagerProtectsCurrentAndPreparedNextAndPreservesFailureReason() async throws {
        let db = try LibraryDatabase()
        let dir = FileManager.default.temporaryDirectory.appending(component: "YinqiCache98-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }

        let sCurrent = Song(id: "cur-1", title: "Current", artist: "A", album: "Al", suffix: "flac")
        let sNext = Song(id: "next-2", title: "PreparedNext", artist: "A", album: "Al", suffix: "flac")
        let sOld = Song(id: "old-3", title: "Evictable", artist: "A", album: "Al", suffix: "flac")
        let sFail = Song(id: "fail-4", title: "Broken", artist: "A", album: "Al", suffix: "flac")

        let cache = AudioCacheManager(
            db: db,
            directory: dir,
            resolveTarget: { song, _ in
                if song.id == sFail.id {
                    throw MusicHTTPError.status(404)
                }
                return StreamTarget(
                    url: URL(string: "https://example.invalid/\(song.id).flac")!,
                    source: .hakoniwa, variant: .original, profile: .ios, resolutionMS: 1
                )
            },
            fetchFile: { _ in
                throw URLError(.timedOut)
            }
        )

        XCTAssertEqual(AudioCacheManager.budgetOptionsGB, [2, 5, 10, 20, 50])

        // Commit 3 auto-cached songs (synthetic FLAC headers).
        for song in [sOld, sCurrent, sNext] {
            let tmp = dir.appending(component: "\(song.id).tmp")
            var data = Data([0x66, 0x4C, 0x61, 0x43])
            data.append(Data(repeating: 0x11, count: 4096))
            try data.write(to: tmp)
            try cache.commitDownloadedFile(from: tmp, song: song, variant: .original, tier: .auto)
        }

        // Protect BOTH current and preparedNext.
        cache.protectedSongIDs = [sCurrent.id, sNext.id]
        cache.clearAutoCache()

        XCTAssertTrue(cache.isCached(sCurrent.id), "Current track must survive auto-cache clear")
        XCTAssertTrue(cache.isCached(sNext.id), "Prepared next track must survive auto-cache clear")
        XCTAssertFalse(cache.isCached(sOld.id), "Unprotected auto-cached track must be evicted")

        // Verify failure reason preservation on pinned download failure.
        cache.updateNetwork(.wifi)
        cache.pinDownloads([sFail])
        for _ in 0..<40 where cache.failedDownloads.isEmpty {
            try? await Task.sleep(for: .milliseconds(25))
        }
        let failed = try XCTUnwrap(cache.failedDownloads.first { $0.song.id == sFail.id })
        XCTAssertTrue(failed.isFailed)
        XCTAssertEqual(failed.errorMessage, "服务端音频文件不存在 (404)")

        // Verify readableFailureReason mapping for common errors.
        XCTAssertEqual(AudioCacheManager.readableFailureReason(for: URLError(.notConnectedToInternet)), "当前无网络连接")
        XCTAssertEqual(AudioCacheManager.readableFailureReason(for: URLError(.timedOut)), "下载超时，请稍后重试")
        XCTAssertEqual(AudioCacheManager.readableFailureReason(for: MusicHTTPError.noSession), "登录已失效，请重新登录")
    }

    // MARK: - 3. IngestJob Control Payload & State Semantics

    func testIngestJobControlActionAndPayloadContract() throws {
        let running = try JSONDecoder().decode(
            IngestJob.self,
            from: Data(#"{"id":"b1:k1","batch":"b1","key":"k1","title":"春泥棒","artist":"ヨルシカ","status":"running"}"#.utf8)
        )
        XCTAssertTrue(running.canPause)
        XCTAssertFalse(running.canResume)
        XCTAssertTrue(running.canExclude)

        let paused = try JSONDecoder().decode(
            IngestJob.self,
            from: Data(#"{"id":"b1:k1","batch":"b1","key":"k1","title":"春泥棒","artist":"ヨルシカ","status":"paused"}"#.utf8)
        )
        XCTAssertTrue(paused.isPaused)
        XCTAssertFalse(paused.canPause)
        XCTAssertTrue(paused.canResume)
        XCTAssertTrue(paused.canExclude)

        let excluded = try JSONDecoder().decode(
            IngestJob.self,
            from: Data(#"{"id":"b2:k9","title":"Old","artist":"A","status":"excluded"}"#.utf8)
        )
        XCTAssertTrue(excluded.isExcluded)
        XCTAssertTrue(excluded.canResume)
        XCTAssertFalse(excluded.canExclude)

        let payloadWithBatch = MusicHTTP.makeIngestControlPayload(job: running, action: .pause, reason: "  稍后再入库  ")
        XCTAssertEqual(payloadWithBatch["batch"] as? String, "b1")
        XCTAssertEqual(payloadWithBatch["key"] as? String, "k1")
        XCTAssertEqual(payloadWithBatch["action"] as? String, "pause")
        XCTAssertEqual(payloadWithBatch["reason"] as? String, "稍后再入库")
        XCTAssertNil(payloadWithBatch["job_id"])

        let payloadWithJobID = MusicHTTP.makeIngestControlPayload(job: excluded, action: .resume)
        XCTAssertEqual(payloadWithJobID["job_id"] as? String, "b2:k9")
        XCTAssertEqual(payloadWithJobID["action"] as? String, "resume")
        XCTAssertNil(payloadWithJobID["reason"])
    }

    // MARK: - 4. macOS Desktop Experience Pure Logic & Persistence

    #if os(macOS)
    func testMacAudioOutputAutoPauseDecisionLogic() {
        let builtInSpeaker = MacAudioOutputDevice(
            id: 10, uid: "built-in", name: "MacBook Pro Speakers",
            transportType: kAudioDeviceTransportTypeBuiltIn, isDefault: true,
            dataSource: MacAudioOutputDevice.internalSpeakerDataSource
        )
        let builtInHeadphones = MacAudioOutputDevice(
            id: 10, uid: "built-in", name: "External Headphones",
            transportType: kAudioDeviceTransportTypeBuiltIn, isDefault: true,
            dataSource: MacAudioOutputDevice.headphoneDataSource
        )
        let airpods = MacAudioOutputDevice(
            id: 20, uid: "bt-airpods", name: "AirPods Pro",
            transportType: kAudioDeviceTransportTypeBluetooth, isDefault: true,
            dataSource: nil
        )
        let usbDAC = MacAudioOutputDevice(
            id: 30, uid: "usb-dac", name: "FiiO K7",
            transportType: kAudioDeviceTransportTypeUSB, isDefault: true,
            dataSource: nil
        )

        // 1. AirPods disconnected (disappeared from device list) -> MUST auto-pause.
        XCTAssertTrue(MacAudioOutputManager.shouldAutoPauseOnOutputChange(
            previousDevice: airpods,
            currentDevice: builtInSpeaker,
            previousDevices: [airpods, builtInSpeaker],
            currentDevices: [builtInSpeaker],
            isUserInitiatedSwitch: false
        ))

        // 2. Wired 3.5mm headphones unplugged on same built-in device ('hdpn' -> 'ispk') -> MUST auto-pause.
        XCTAssertTrue(MacAudioOutputManager.shouldAutoPauseOnOutputChange(
            previousDevice: builtInHeadphones,
            currentDevice: builtInSpeaker,
            previousDevices: [builtInHeadphones],
            currentDevices: [builtInSpeaker],
            isUserInitiatedSwitch: false
        ))

        // 3. User explicitly switched from AirPods to MacBook Speakers -> MUST NOT auto-pause.
        XCTAssertFalse(MacAudioOutputManager.shouldAutoPauseOnOutputChange(
            previousDevice: airpods,
            currentDevice: builtInSpeaker,
            previousDevices: [airpods, builtInSpeaker],
            currentDevices: [airpods, builtInSpeaker],
            isUserInitiatedSwitch: true
        ))

        // 4. Plugging IN headphones (speaker -> AirPods, speaker still available) -> MUST NOT auto-pause.
        XCTAssertFalse(MacAudioOutputManager.shouldAutoPauseOnOutputChange(
            previousDevice: builtInSpeaker,
            currentDevice: airpods,
            previousDevices: [builtInSpeaker],
            currentDevices: [airpods, builtInSpeaker],
            isUserInitiatedSwitch: false
        ))

        // 5. Control Center switch from USB DAC to built-in speakers while DAC is STILL connected -> MUST NOT falsely auto-pause.
        XCTAssertFalse(MacAudioOutputManager.shouldAutoPauseOnOutputChange(
            previousDevice: usbDAC,
            currentDevice: builtInSpeaker,
            previousDevices: [usbDAC, builtInSpeaker],
            currentDevices: [usbDAC, builtInSpeaker],
            isUserInitiatedSwitch: false
        ))

        // 5b. USB DAC physically unplugged (vanished from currentDevices) -> MUST auto-pause.
        XCTAssertTrue(MacAudioOutputManager.shouldAutoPauseOnOutputChange(
            previousDevice: usbDAC,
            currentDevice: builtInSpeaker,
            previousDevices: [usbDAC, builtInSpeaker],
            currentDevices: [builtInSpeaker],
            isUserInitiatedSwitch: false
        ))

        // 6. Live CoreAudio enumeration runs cleanly without crash.
        let liveDevices = MacAudioOutputManager.enumerateOutputDevices()
        let defaultCount = liveDevices.filter(\.isDefault).count
        XCTAssertLessThanOrEqual(defaultCount, 1)
    }

    @MainActor
    func testMacDesktopAndLyricsStatePersistence() throws {
        let suiteName = "Yinqi98.DesktopPersist.\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suiteName))
        defer { defaults.removePersistentDomain(forName: suiteName) }

        let ctrl1 = MacDesktopController(defaults: defaults, autoStartAudioOutput: false)
        XCTAssertEqual(ctrl1.sidebarSelection, .listen)
        XCTAssertFalse(ctrl1.showsDesktopLyrics)
        XCTAssertFalse(ctrl1.desktopLyrics.isClickThroughLocked)
        XCTAssertEqual(ctrl1.desktopLyrics.fontSize, MacDesktopLyricsController.defaultFontSize, accuracy: 0.01)
        XCTAssertEqual(ctrl1.desktopLyrics.opacity, MacDesktopLyricsController.defaultOpacity, accuracy: 0.01)

        // Mutate persisted state & test clamping.
        ctrl1.sidebarSelection = .playlist("pl-42")
        ctrl1.showsDesktopLyrics = true
        ctrl1.desktopLyrics.isClickThroughLocked = true
        ctrl1.desktopLyrics.fontSize = 99 // clamps to maxFontSize (36)
        ctrl1.desktopLyrics.opacity = 0.1 // clamps to minOpacity (0.35)
        XCTAssertEqual(ctrl1.desktopLyrics.fontSize, MacDesktopLyricsController.maxFontSize, accuracy: 0.01)
        XCTAssertEqual(ctrl1.desktopLyrics.opacity, MacDesktopLyricsController.minOpacity, accuracy: 0.01)

        ctrl1.desktopLyrics.fontSize = 28
        ctrl1.desktopLyrics.opacity = 0.75

        // Recreate controller from the same UserDefaults and assert full restoration.
        let ctrl2 = MacDesktopController(defaults: defaults, autoStartAudioOutput: false)
        XCTAssertEqual(ctrl2.sidebarSelection, .playlist("pl-42"))
        XCTAssertTrue(ctrl2.showsDesktopLyrics)
        XCTAssertTrue(ctrl2.desktopLyrics.isClickThroughLocked)
        XCTAssertEqual(ctrl2.desktopLyrics.fontSize, 28, accuracy: 0.01)
        XCTAssertEqual(ctrl2.desktopLyrics.opacity, 0.75, accuracy: 0.01)
    }

    func testMacSongSortCacheAvoidsRedundantReSorts() {
        let songs = (0..<500).map { i in
            Song(id: "s-\(i)", title: "Track \(String(format: "%04d", 500 - i))", artist: "Artist \(i % 7)", album: "Album \(i % 13)", duration: Double(120 + i))
        }
        var cache = MacSongSortCache()

        let first = cache.updateIfNeeded(songs: songs, sort: .title)
        XCTAssertEqual(cache.recomputeCount, 1)
        XCTAssertEqual(first.first?.id, "s-499")

        // Calling again with identical song IDs and sort must be a cache hit (0 re-sorts).
        let second = cache.updateIfNeeded(songs: songs, sort: .title)
        XCTAssertEqual(cache.recomputeCount, 1)
        XCTAssertEqual(second.first?.id, "s-499")

        // Changing sort triggers exactly 1 re-sort.
        let byDuration = cache.updateIfNeeded(songs: songs, sort: .duration)
        XCTAssertEqual(cache.recomputeCount, 2)
        XCTAssertEqual(byDuration.first?.id, "s-499")

        // Changing song ID list triggers exactly 1 re-sort.
        let subset = Array(songs.prefix(100))
        let subSorted = cache.updateIfNeeded(songs: subset, sort: .duration)
        XCTAssertEqual(cache.recomputeCount, 3)
        XCTAssertEqual(subSorted.count, 100)
    }

    func testMacArtPreviewAdaptiveSizingScalesWithContainer() {
        let small = MacArtPreview.adaptivePreviewSize(containerSize: CGSize(width: 860, height: 620))
        let large = MacArtPreview.adaptivePreviewSize(containerSize: CGSize(width: 1728, height: 1117))
        XCTAssertGreaterThan(large.width, small.width)
        XCTAssertGreaterThan(large.height, small.height)
        XCTAssertGreaterThanOrEqual(small.width, 700)
        XCTAssertLessThanOrEqual(large.width, 1240)
    }
    #endif
}
