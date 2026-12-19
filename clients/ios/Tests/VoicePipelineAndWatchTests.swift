import AVFoundation
import XCTest
@testable import Hibi

final class VoicePipelineAndWatchTests: XCTestCase {
    private let tokyoTZ = TimeZone(identifier: "Asia/Tokyo")!

    private func date(_ iso: String) -> Date {
        ISO8601DateFormatter().date(from: iso)!
    }

    private func makeTempDir() -> URL {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("hakoniwa-voice-\(UUID().uuidString)", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    /// 合成一段线性 PCM `.caf` 音频（`amplitude == 0` 为纯静音）供 `SpeechActivityDetector` 实测
    private func writeSyntheticAudio(to url: URL, seconds: Double = 2.0, amplitude: Float = 0.0, sampleRate: Double = 16000) throws {
        let format = AVAudioFormat(standardFormatWithSampleRate: sampleRate, channels: 1)!
        let totalFrames = AVAudioFrameCount(sampleRate * seconds)
        let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: totalFrames)!
        buffer.frameLength = totalFrames
        let ptr = buffer.floatChannelData![0]
        for i in 0..<Int(totalFrames) {
            if amplitude == 0 {
                ptr[i] = 0
            } else {
                ptr[i] = amplitude * sin(Float(i) * 2.0 * .pi * 220.0 / Float(sampleRate))
            }
        }
        let file = try AVAudioFile(forWriting: url, settings: format.settings)
        try file.write(from: buffer)
    }

    // MARK: - 1. 全仓名称统一「箱庭」与底层签名守护契约

    func testUserVisibleStringsAndPermissionsUnifiedToHakoniwa() {
        let legacyLife = "「人" + "生」"
        let legacyHibiJP = "日" + "々"

        let errNotCfg = APIError.notConfigured.errorDescription ?? ""
        let errHTTP = APIError.http(502, "bad gateway").errorDescription ?? ""
        let recNoPerm = RecorderError.noPermission.errorDescription ?? ""

        for text in [errNotCfg, errHTTP, recNoPerm] {
            XCTAssertTrue(text.contains("箱庭"), "用户可见错误提示应统一称箱庭: \(text)")
            XCTAssertFalse(text.contains(legacyLife), "不应残留旧名: \(text)")
            XCTAssertFalse(text.contains(legacyHibiJP), "不应残留旧日文名: \(text)")
        }

        let info = Bundle.main.infoDictionary ?? [:]
        XCTAssertEqual(info["CFBundleDisplayName"] as? String, "箱庭")
        let micDesc = (info["NSMicrophoneUsageDescription"] as? String) ?? ""
        XCTAssertTrue(micDesc.contains("箱庭"), "麦克风权限说明应写明箱庭")
        XCTAssertTrue(micDesc.contains("谷歌网盘"), "麦克风权限说明应如实说明归档谷歌网盘")
        XCTAssertFalse(micDesc.contains(legacyLife))
        XCTAssertFalse(micDesc.contains(legacyHibiJP))
        let speechDesc = (info["NSSpeechRecognitionUsageDescription"] as? String) ?? ""
        XCTAssertTrue(speechDesc.contains("箱庭") && speechDesc.contains("对话"), "按住说话对讲机应明确说明语音识别用于箱庭台面对话")

        // 守护底层签名与共享组 ID 不变，确保真机已授健康权限与 Passkey 不失效
        XCTAssertEqual(Bundle.main.bundleIdentifier, "org.hakoniwa.hibi")
        XCTAssertEqual(SharedSpaceConstants.appGroupID, "group.org.hakoniwa.hibi")
        XCTAssertEqual(AppModel.bgTask, "org.hakoniwa.hibi.sync")
    }

    // MARK: - 2. SpeechActivityDetector 纯静音识别滤除与重点星标强制保留

    func testSpeechActivityDetectorFiltersPureSilenceAndKeepsFlagged() async throws {
        let dir = makeTempDir()
        defer { try? FileManager.default.removeItem(at: dir) }

        let silentURL = dir.appendingPathComponent("pure-silence.caf")
        try writeSyntheticAudio(to: silentURL, seconds: 2.5, amplitude: 0.0)

        let unflaggedResult = await SpeechActivityDetector.analyze(url: silentURL, flagged: false)
        XCTAssertEqual(unflaggedResult, .silent)
        XCTAssertFalse(unflaggedResult.shouldUpload, "纯静音且未打星标的片段应在本地直接滤除")

        let flaggedResult = await SpeechActivityDetector.analyze(url: silentURL, flagged: true)
        XCTAssertTrue(flaggedResult.shouldUpload, "flagged == true 的重点片段必须强制保留不滤除")

        XCTAssertEqual(WatchTransfer.segmentSeconds, 600, "手表与手机统一采用 10 分钟（600s）黄金切块")
        XCTAssertEqual(PhoneRecorder.settings[AVEncoderBitRateKey] as? Int, 32000)
        XCTAssertEqual(PhoneRecorder.settings[AVSampleRateKey] as? Int, 16000)
        XCTAssertEqual(PhoneRecorder.settings[AVNumberOfChannelsKey] as? Int, 1)
    }

    // MARK: - 3. VoiceAudioUploader URL 构造、静音跳过清理与原音上传推进

    func testVoiceAudioUploaderQueryAndPipelineExecution() async throws {
        let start = date("2026-11-19T01:00:00Z")
        let end = date("2026-11-19T01:10:00Z")
        let segWatch = Segment(
            id: "watch-seg-01",
            device: .watch,
            startedAt: start,
            endedAt: end,
            fileName: "watch-seg-01.m4a",
            flagged: true
        )
        let baseURL = URL(string: "https://hakoniwa.example.com")!
        let uploadURL = try VoiceAudioUploader.makeUploadURL(baseServer: baseURL, segment: segWatch, ext: ".m4a", tz: tokyoTZ)

        XCTAssertEqual(uploadURL.path, "/api/connectors/voice-audio")
        XCTAssertTrue(uploadURL.query?.contains("%2B09:00") == true, "时区 + 号在 query 中必须编码为 %2B，防后端解析为空格")

        let comps = try XCTUnwrap(URLComponents(url: uploadURL, resolvingAgainstBaseURL: false))
        let queryMap = Dictionary(uniqueKeysWithValues: (comps.queryItems ?? []).map { ($0.name, $0.value ?? "") })
        XCTAssertEqual(queryMap["id"], "watch-seg-01")
        XCTAssertEqual(queryMap["device"], "箱庭手表")
        XCTAssertEqual(queryMap["started_at"], "2026-11-19T10:00:00+09:00")
        XCTAssertEqual(queryMap["ended_at"], "2026-11-19T10:10:00+09:00")
        XCTAssertEqual(queryMap["flagged"], "true")
        XCTAssertEqual(queryMap["ext"], ".m4a")

        // 端到端流水线验证：1 段纯静音（本地删除且 0 网络请求） + 1 段有人声（POST 二进制直传并推进状态）
        let rootDir = makeTempDir()
        defer { try? FileManager.default.removeItem(at: rootDir) }

        let store = await MainActor.run { Store(root: rootDir) }
        let recDir = await MainActor.run { store.recordingsDir }

        let silentSeg = Segment(id: "phone-silent", device: .phone, startedAt: start, endedAt: end, fileName: "phone-silent.caf", flagged: false)
        let speechSeg = Segment(id: "watch-speech", device: .watch, startedAt: start.addingTimeInterval(600), endedAt: end.addingTimeInterval(600), fileName: "watch-speech.m4a", flagged: false)

        let silentFile = recDir.appendingPathComponent(silentSeg.fileName)
        try writeSyntheticAudio(to: silentFile, seconds: 2.0, amplitude: 0.0)
        let speechPayload = Data([0x00, 0x00, 0x00, 0x1C, 0x66, 0x74, 0x79, 0x70, 0x4D, 0x34, 0x41, 0x20])
        let speechFile = recDir.appendingPathComponent(speechSeg.fileName)
        try speechPayload.write(to: speechFile)

        await MainActor.run {
            store.add(silentSeg)
            store.add(speechSeg)
        }

        let cfg = URLSessionConfiguration.ephemeral
        cfg.protocolClasses = [MockVoiceURLProtocol.self]
        let mockSession = URLSession(configuration: cfg)
        let api = try APIClient(server: "https://hakoniwa.example.com", key: "hk_voice_secret", session: mockSession)

        var capturedRequests: [(url: URL, method: String, auth: String?, contentType: String?, body: Data)] = []
        MockVoiceURLProtocol.handler = { req in
            let body = Self.readRequestBody(req)
            capturedRequests.append((
                url: req.url!,
                method: req.httpMethod ?? "",
                auth: req.value(forHTTPHeaderField: "Authorization"),
                contentType: req.value(forHTTPHeaderField: "Content-Type"),
                body: body
            ))
            let ack = Data(#"{"ok":true,"archived_to_drive":true}"#.utf8)
            return (HTTPURLResponse(url: req.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, ack)
        }

        try await VoiceAudioUploader.processPending(store: store, api: api, tz: tokyoTZ) { url, flagged in
            if url.lastPathComponent == "phone-silent.caf" {
                return await SpeechActivityDetector.analyze(url: url, flagged: flagged)
            }
            return .hasSpeech(speechSeconds: 42.5)
        }

        // 纯静音段绝不发网络请求，且本地空文件已被立即删除、计入当日静音滤除数
        XCTAssertEqual(capturedRequests.count, 1, "纯静音段不发网络请求，仅有人声段上传")
        XCTAssertFalse(FileManager.default.fileExists(atPath: silentFile.path), "纯静音文件应立即在本地清理")

        let req = capturedRequests[0]
        XCTAssertEqual(req.method, "POST")
        XCTAssertEqual(req.auth, "Bearer hk_voice_secret")
        XCTAssertEqual(req.contentType, "application/octet-stream")
        XCTAssertEqual(req.body, speechPayload)
        XCTAssertTrue(req.url.query?.contains("id=watch-speech") == true)

        await MainActor.run {
            XCTAssertEqual(store.filteredSilenceCount(on: start, tz: tokyoTZ), 1)
            let updatedSilent = store.segments.first { $0.id == "phone-silent" }!
            XCTAssertTrue(updatedSilent.isSilent)
            XCTAssertTrue(updatedSilent.audioDeleted)
            XCTAssertFalse(updatedSilent.needsUpload)

            let updatedSpeech = store.segments.first { $0.id == "watch-speech" }!
            XCTAssertTrue(updatedSpeech.uploaded)
            XCTAssertTrue(updatedSpeech.archivedToDrive)
            XCTAssertFalse(updatedSpeech.needsUpload)
            XCTAssertTrue(FileManager.default.fileExists(atPath: speechFile.path), "上传成功后的原音默认保留 7 天供本地回溯")

            // 8 天后自动清理已上传原音
            store.pruneAudio(keepDays: 7, now: end.addingTimeInterval(8 * 86400))
            XCTAssertFalse(FileManager.default.fileExists(atPath: speechFile.path))
            XCTAssertTrue(store.segments.first { $0.id == "watch-speech" }!.audioDeleted)
        }

        // 验证 GET /api/connectors/voice-status 响应解析（含 gdrive.writable == false 提醒触发条件）
        let statusJSON = Data("""
        {"today":{"total":6,"watch":5,"phone":1,"filtered":3,"archived":4},"gdrive":{"writable":false}}
        """.utf8)
        let parsedStatus = VoiceConnectorStatus.parse(from: statusJSON)
        XCTAssertEqual(parsedStatus, VoiceConnectorStatus(
            todayTotal: 6,
            todayWatch: 5,
            todayPhone: 1,
            todayFiltered: 3,
            todayArchived: 4,
            gdriveWritable: false
        ))
    }

    // MARK: - 4. 手表段 Sidecar 元数据编解码与离线防丢恢复逻辑

    func testWatchSegmentSidecarAndOfflineRecovery() throws {
        let dir = makeTempDir()
        defer { try? FileManager.default.removeItem(at: dir) }

        let sc1 = WatchSegmentSidecar(id: "watch-1", start: 1_700_000_000, end: 1_700_000_600, flagged: false)
        let sc2 = WatchSegmentSidecar(id: "watch-2", start: 1_700_000_600, end: 1_700_001_200, flagged: true)
        let sc3 = WatchSegmentSidecar(id: "watch-3", start: 1_700_001_200, end: 1_700_001_800, flagged: false)

        // 往返编解码与 metadata 字典转换
        try WatchSegmentRecovery.writeSidecar(sc2, in: dir)
        let url2 = WatchSegmentRecovery.audioURL(for: sc2.id, in: dir)
        try Data(repeating: 0xAB, count: 4096).write(to: url2)
        XCTAssertEqual(WatchSegmentRecovery.readSidecar(forAudio: url2), sc2)
        XCTAssertEqual(WatchSegmentSidecar.from(metadata: sc2.metadataDict), sc2)

        // 模拟：watch-1 已在 WCSession 队列中；watch-2、watch-3 待补传；watch-active 正在录音中；watch-orphan 无 sidecar 但有音频
        let url1 = WatchSegmentRecovery.audioURL(for: sc1.id, in: dir)
        let url3 = WatchSegmentRecovery.audioURL(for: sc3.id, in: dir)
        let urlActive = WatchSegmentRecovery.audioURL(for: "watch-active", in: dir)
        let urlOrphan = WatchSegmentRecovery.audioURL(for: "watch-orphan", in: dir)
        let urlTinyScrap = WatchSegmentRecovery.audioURL(for: "watch-scrap", in: dir)

        try WatchSegmentRecovery.writeSidecar(sc1, in: dir)
        try WatchSegmentRecovery.writeSidecar(sc3, in: dir)
        for u in [url1, url3, urlActive, urlOrphan] {
            try Data(repeating: 0xCD, count: 2048).write(to: u)
        }
        try Data(repeating: 0x00, count: 128).write(to: urlTinyScrap) // < 1KB 残片应自动清理

        let toEnqueue = WatchSegmentRecovery.pendingSegmentsToEnqueue(
            in: dir,
            activeSegmentID: "watch-active",
            outstandingFileURLs: [url1]
        )
        XCTAssertEqual(toEnqueue.map(\.sidecar.id), ["watch-2", "watch-3", "watch-orphan"])
        XCTAssertEqual(toEnqueue.first?.sidecar.flagged, true)
        XCTAssertFalse(FileManager.default.fileExists(atPath: urlTinyScrap.path), "极小空残片应自动清理")
        XCTAssertTrue(FileManager.default.fileExists(atPath: urlActive.path), "正在录的当前段绝不能误删或提前入队")

        // 模拟 didFinish 传输确认成功（error == nil）：同时清理 .m4a 与 .json sidecar
        WatchSegmentRecovery.removeCompletedSegment(audioURL: url1)
        XCTAssertFalse(FileManager.default.fileExists(atPath: url1.path))
        XCTAssertFalse(FileManager.default.fileExists(atPath: WatchSegmentRecovery.sidecarURL(for: sc1.id, in: dir).path))

        // 验证积压上限淘汰：优先删最老的非星标段，保护 flagged == true 的重点段
        WatchSegmentRecovery.enforceStorageCap(in: dir, activeSegmentID: "watch-active", maxSegments: 1)
        XCTAssertTrue(FileManager.default.fileExists(atPath: url2.path), "星标段 watch-2 应被优先保留")
        XCTAssertFalse(FileManager.default.fileExists(atPath: url3.path), "非星标旧段应先被淘汰")
    }

    // MARK: - 5. 表盘复杂功能状态快照、URL 路由与麦克风电平归一化单测

    func testWatchWidgetSnapshotStoreDeepLinkAndAudioMetering() throws {
        XCTAssertEqual(WatchComplicationConstants.appGroupID, "group.org.hakoniwa.hibi")
        XCTAssertEqual(WatchComplicationConstants.urlScheme, "hakoniwa-watch")

        let suiteName = "org.hakoniwa.hibi.tests.watchwidget.\(UUID().uuidString)"
        let isolatedDefaults = try XCTUnwrap(UserDefaults(suiteName: suiteName))
        defer { isolatedDefaults.removePersistentDomain(forName: suiteName) }

        let store = WatchComplicationStore(defaults: isolatedDefaults)
        XCTAssertEqual(store.load(), .idle)

        let since = date("2026-11-19T01:00:00Z")
        let t1 = date("2026-11-19T01:12:34Z")
        let activeSnap = WatchWidgetSnapshot(
            isRecording: true,
            since: since,
            sentToday: 7,
            pendingTransfers: 1,
            flagged: true,
            updatedAt: t1
        )
        XCTAssertTrue(store.save(activeSnap, reloadTimelines: false), "首次写入快照应报告实质内容变更")
        XCTAssertEqual(store.load(), activeSnap)

        var sameContentLater = activeSnap
        sameContentLater.updatedAt = t1.addingTimeInterval(30)
        XCTAssertFalse(store.save(sameContentLater, reloadTimelines: false), "仅 updatedAt 变化不应触发重复 reload 预算")

        var stoppedSnap = sameContentLater
        stoppedSnap.isRecording = false
        stoppedSnap.since = nil
        stoppedSnap.flagged = false
        XCTAssertTrue(store.save(stoppedSnap, reloadTimelines: false), "停止录音状态变化应报告变更")
        XCTAssertEqual(store.load(), stoppedSnap)

        // URL Scheme 路由解析与已采集时长格式化
        XCTAssertEqual(WatchComplicationStore.parseRoute(from: URL(string: "hakoniwa-watch://start")!), .start)
        XCTAssertEqual(WatchComplicationStore.parseRoute(from: URL(string: "hakoniwa-watch://face")!), .face)
        XCTAssertNil(WatchComplicationStore.parseRoute(from: URL(string: "hakoniwa://desk")!))
        XCTAssertNil(WatchComplicationStore.parseRoute(from: URL(string: "hakoniwa-watch://unknown")!))

        XCTAssertEqual(WatchComplicationStore.formatElapsed(since: nil, now: t1), "00:00:00")
        XCTAssertEqual(WatchComplicationStore.formatElapsed(since: since, now: since.addingTimeInterval(3723)), "01:02:03")
        XCTAssertEqual(WatchComplicationStore.formatElapsed(since: t1, now: since), "00:00:00")

        // 实时麦克风分贝 (-55dB ... -5dB) 归一化与 5 格微条比例
        XCTAssertEqual(WatchAudioMetering.normalizePower(-160.0), 0.0, accuracy: 0.0001)
        XCTAssertEqual(WatchAudioMetering.normalizePower(-55.0), 0.0, accuracy: 0.0001)
        XCTAssertEqual(WatchAudioMetering.normalizePower(-30.0), 0.5, accuracy: 0.0001)
        XCTAssertEqual(WatchAudioMetering.normalizePower(-5.0), 1.0, accuracy: 0.0001)
        XCTAssertEqual(WatchAudioMetering.normalizePower(0.0), 1.0, accuracy: 0.0001)
        XCTAssertEqual(WatchAudioMetering.normalizePower(.nan), 0.0, accuracy: 0.0001)
        XCTAssertEqual(WatchAudioMetering.normalizePower(-.infinity), 0.0, accuracy: 0.0001)

        let silentBars = WatchAudioMetering.barScales(for: 0.0)
        let loudBars = WatchAudioMetering.barScales(for: 0.85)
        XCTAssertEqual(silentBars.count, 5)
        XCTAssertEqual(loudBars.count, 5)
        for i in 0..<5 {
            XCTAssertGreaterThanOrEqual(silentBars[i], 0.22)
            XCTAssertGreaterThan(loudBars[i], silentBars[i])
            XCTAssertLessThanOrEqual(loudBars[i], 1.0)
        }
    }

    // MARK: - 6. 无缝分段音频写入器（48kHz -> 16kHz AAC .m4a 重采样与不断流原子轮转）

    func testSeamlessAudioSegmentWriterResamplesAndRotatesWithoutGap() throws {
        let dir = makeTempDir()
        defer { try? FileManager.default.removeItem(at: dir) }

        let writer = SeamlessAudioSegmentWriter(segmentsDir: dir, maxSegmentSeconds: 3.0)
        let t0 = date("2026-11-19T02:00:00Z")
        let firstSeg = try writer.startNewSession(now: t0)
        let bm1 = writer.addBookmark(now: t0.addingTimeInterval(1.24))
        let bm2 = writer.addBookmark(now: t0.addingTimeInterval(2.67))
        XCTAssertEqual(bm1 ?? -1, 1.2, accuracy: 0.01)
        XCTAssertEqual(bm2 ?? -1, 2.7, accuracy: 0.01)

        let rotatedExp = expectation(description: "满分段时长自动原子轮转且不断流")
        var rotatedCompleted: SeamlessAudioSegmentWriter.CompletedSegment?
        var rotatedNext: SeamlessAudioSegmentWriter.ActiveSegment?
        writer.onAutoRotated = { done, next in
            rotatedCompleted = done
            rotatedNext = next
            rotatedExp.fulfill()
        }

        // 模拟 Ultra 2 硬件输入 48kHz Float32（每块 4800 帧 = 0.1s），连续灌入 32 块（3.2s > 3.0s 触发无缝切段）
        let hwFormat = AVAudioFormat(standardFormatWithSampleRate: 48_000, channels: 1)!
        var sampledLevel: Float = 0
        for step in 0..<32 {
            let frames: AVAudioFrameCount = 4_800
            let buf = AVAudioPCMBuffer(pcmFormat: hwFormat, frameCapacity: frames)!
            buf.frameLength = frames
            let ptr = buf.floatChannelData![0]
            for i in 0..<Int(frames) {
                ptr[i] = 0.35 * sin(Float(i) * 2.0 * .pi * 440.0 / 48_000.0)
            }
            let stamp = t0.addingTimeInterval(Double(step + 1) * 0.1)
            writer.append(buffer: buf, now: stamp, computeLevel: step == 5) { level in
                sampledLevel = level
            }
        }
        wait(for: [rotatedExp], timeout: 5.0)

        // 继续往轮转后的第 2 段灌入 2.2s 数据，再正常 stopSession
        for step in 0..<22 {
            let frames: AVAudioFrameCount = 4_800
            let buf = AVAudioPCMBuffer(pcmFormat: hwFormat, frameCapacity: frames)!
            buf.frameLength = frames
            let ptr = buf.floatChannelData![0]
            for i in 0..<Int(frames) { ptr[i] = 0 }
            let stamp = t0.addingTimeInterval(3.2 + Double(step + 1) * 0.1)
            writer.append(buffer: buf, now: stamp)
        }
        writer.flushForTesting()
        let secondCompleted = writer.stopSession(now: t0.addingTimeInterval(5.5))

        XCTAssertGreaterThan(sampledLevel, 0.5, "实时分贝计量应从 48kHz 输入流重采样块中算出有效归一化电平")

        let done1 = try XCTUnwrap(rotatedCompleted)
        XCTAssertEqual(done1.sidecar.id, firstSeg.id)
        XCTAssertTrue(done1.sidecar.flagged, "当前段星标必须在自动切段刷盘时准确写入 sidecar")
        XCTAssertEqual(done1.sidecar.bookmarks, [1.2, 2.7], "秒级重点书签必须准确持久化并在 sidecar 往返保留")
        XCTAssertTrue(FileManager.default.fileExists(atPath: done1.audioURL.path))
        XCTAssertEqual(WatchSegmentRecovery.readSidecar(forAudio: done1.audioURL)?.bookmarks, [1.2, 2.7])
        let segWithBookmarks = Segment(
            id: done1.sidecar.id,
            device: .watch,
            startedAt: t0,
            endedAt: t0.addingTimeInterval(3.2),
            fileName: done1.audioURL.lastPathComponent,
            flagged: true,
            bookmarks: done1.sidecar.bookmarks
        )
        let bmUploadURL = try VoiceAudioUploader.makeUploadURL(
            baseServer: URL(string: "https://hakoniwa.example.com")!,
            segment: segWithBookmarks,
            tz: tokyoTZ
        )
        XCTAssertTrue(bmUploadURL.query?.contains("bookmarks=1.2,2.7") == true, "上传 URL 应透传秒级书签参数")

        // 验证写出的 .m4a 可被 AVAudioFile 正常解码且采样率为 16kHz 单声道
        let decoded1 = try AVAudioFile(forReading: done1.audioURL)
        XCTAssertEqual(decoded1.fileFormat.sampleRate, 16_000, accuracy: 1.0)
        XCTAssertEqual(decoded1.fileFormat.channelCount, 1)
        XCTAssertGreaterThan(Double(decoded1.length) / decoded1.processingFormat.sampleRate, 2.5)

        let nextActive = try XCTUnwrap(rotatedNext)
        let done2 = try XCTUnwrap(secondCompleted)
        XCTAssertEqual(done2.sidecar.id, nextActive.id)
        XCTAssertFalse(done2.sidecar.flagged, "新一段默认重置星标为 false")
        let decoded2 = try AVAudioFile(forReading: done2.audioURL)
        XCTAssertGreaterThan(Double(decoded2.length) / decoded2.processingFormat.sampleRate, 1.8)
    }

    // MARK: - 7. 手表贴身感知快照、专注节拍、1 秒拍板协议与并行 PCM 帧旁路单测

    func testWatchCompanionProtocolAndParallelPCMFrameHook() throws {
        let sensor = WatchSensorSnapshot(
            heartRate: 76,
            hrvMs: 58,
            stepsToday: 6240,
            activityState: "步行中",
            ambientDb: -50,
            capturedAt: 1_760_000_000
        )
        let sensorData = try JSONEncoder().encode(sensor)
        XCTAssertEqual(try JSONDecoder().decode(WatchSensorSnapshot.self, from: sensorData), sensor)
        XCTAssertTrue(sensor.compactSummary.contains("心率 76"))
        XCTAssertTrue(sensor.compactSummary.contains("步行中"))
        XCTAssertTrue(sensor.compactSummary.contains("环境安静"))

        let focus = WatchFocusSnapshot(sessionId: "s-1", kind: "body_doubling", title: "写论文第三节", targetAt: Date().timeIntervalSince1970 + 1500)
        let focusData = try JSONEncoder().encode(focus)
        let decodedFocus = try JSONDecoder().decode(WatchFocusSnapshot.self, from: focusData)
        XCTAssertEqual(decodedFocus.sessionId, "s-1")
        XCTAssertGreaterThan(decodedFocus.remainingSeconds, 1400)

        let card = WatchDecisionCard(id: "77", kind: "draft", title: "发信：周四面谈", detail: "答复及川老师", confirmLabel: "发送")
        let cardData = try JSONEncoder().encode(card)
        XCTAssertEqual(try JSONDecoder().decode(WatchDecisionCard.self, from: cardData), card)

        // 验证 24h 录音写入器旁路 `onPCM16kFrame` 在不中断写盘的前提下并行输出 16kHz PCM 帧与响度
        let dir = makeTempDir()
        defer { try? FileManager.default.removeItem(at: dir) }
        let writer = SeamlessAudioSegmentWriter(segmentsDir: dir, maxSegmentSeconds: 600)
        var capturedFrames = 0
        var lastDB: Float = -80
        writer.onPCM16kFrame = { samples, db, _ in
            if !samples.isEmpty {
                capturedFrames += 1
                lastDB = db
            }
        }
        _ = try writer.startNewSession(now: Date(timeIntervalSince1970: 1_760_000_000))
        let fmt = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 16_000, channels: 1, interleaved: false)!
        let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: 1600)!
        buf.frameLength = 1600
        if let ch = buf.floatChannelData?[0] {
            for i in 0..<1600 {
                ch[i] = 0.25 * sin(Float(i) * 0.1)
            }
        }
        writer.append(buffer: buf, now: Date(timeIntervalSince1970: 1_760_000_001))
        writer.flushForTesting()
        _ = writer.stopSession(now: Date(timeIntervalSince1970: 1_760_000_005))

        XCTAssertEqual(capturedFrames, 1, "并行旁路应准确收到 16kHz 帧供抬腕对讲环形缓冲使用")
        XCTAssertGreaterThan(lastDB, -25, "正弦语音测试帧分贝应显著高于底噪")
    }

    // MARK: - 8. 常驻表盘天气解析、未开 24h 录音单句旁路、Apple Pay 个人/代购分账卡单测

    @MainActor
    func testWeatherBriefParsingStreamOnlyMicAndApplePaySplit() throws {
        // 1) Open-Meteo 解析：气温四舍五入、WMO 映射与未来 6h 降雨提示
        let now = Date()
        let curHour = Calendar.current.component(.hour, from: now)
        let rainHour = curHour < 22 ? (curHour + 2) : curHour
        let sampleWeather = Data("""
        {
          "current": {"temperature_2m": 14.6, "weather_code": 2},
          "hourly": {
            "time": ["2026-11-26T\(String(format: "%02d", curHour)):00", "2026-11-26T\(String(format: "%02d", rainHour)):00"],
            "precipitation_probability": [10, 75]
          }
        }
        """.utf8)
        let parsed = try XCTUnwrap(WeatherBriefService.parseOpenMeteo(data: sampleWeather, now: now))
        XCTAssertEqual(parsed.tempC, 15)
        XCTAssertEqual(parsed.condition, "多云")
        XCTAssertTrue(parsed.isFresh)
        XCTAssertNotNil(parsed.rainHint)
        let weatherData = try JSONEncoder().encode(parsed)
        XCTAssertEqual(try JSONDecoder().decode(WatchWeatherSnapshot.self, from: weatherData), parsed)

        // 2) WatchDecisionCard 向后兼容旧缓存（缺少 secondaryLabel 时默认 "留电脑"）及自定义双按钮
        let legacyJSON = Data(#"{"id":"9","kind":"butler","title":"T","detail":"D","confirmLabel":"好"}"#.utf8)
        let decodedLegacy = try JSONDecoder().decode(WatchDecisionCard.self, from: legacyJSON)
        XCTAssertEqual(decodedLegacy.secondaryLabel, "留电脑")

        // 3) Apple Pay 便利店/快递商户识别与 App Group 分账卡读写
        XCTAssertTrue(PendingApplePaySplit.isAmbiguousMerchant("ローソン 高田馬場店"))
        XCTAssertTrue(PendingApplePaySplit.isAmbiguousMerchant("ヤマト運輸"))
        XCTAssertFalse(PendingApplePaySplit.isAmbiguousMerchant("早稲田食堂"))

        let suiteName = "org.hakoniwa.hibi.tests.applepay.\(UUID().uuidString)"
        let isoDefaults = try XCTUnwrap(UserDefaults(suiteName: suiteName))
        defer { isoDefaults.removePersistentDomain(forName: suiteName) }

        let ev = ApplePayEvent(
            merchant: "ファミリーマート 早稲田",
            card: "Visa",
            amount: "680",
            currency: "JPY",
            locationName: "",
            lat: nil,
            lon: nil,
            occurredAt: Date()
        )
        PendingApplePaySplit.saveIfAmbiguous(ev, defaults: isoDefaults)
        let loaded = try XCTUnwrap(PendingApplePaySplit.loadFresh(defaults: isoDefaults))
        XCTAssertEqual(loaded.card.kind, "apple_pay")
        XCTAssertEqual(loaded.card.confirmLabel, "自己花销")
        XCTAssertEqual(loaded.card.secondaryLabel, "煤炉/代购")
        var newer = ev
        newer.amount = "900"
        PendingApplePaySplit.saveIfAmbiguous(newer, defaults: isoDefaults)
        XCTAssertNil(PendingApplePaySplit.take(id: loaded.card.id, defaults: isoDefaults))
        XCTAssertEqual(PendingApplePaySplit.take(id: newer.externalID, defaults: isoDefaults)?.amount, "900")
        XCTAssertNil(PendingApplePaySplit.take(id: newer.externalID, defaults: isoDefaults))
        PendingApplePaySplit.saveIfAmbiguous(ev, defaults: isoDefaults)
        XCTAssertNil(PendingApplePaySplit.take(id: ev.externalID, now: ev.occurredAt.addingTimeInterval(7200), defaults: isoDefaults))
        XCTAssertNil(PendingApplePaySplit.loadFresh(defaults: isoDefaults))

        // 4) 未开 24h 录音时，startStreamOnly() 仅输出 16kHz 旁路帧且不落盘任何 .m4a 文件
        let dir = makeTempDir()
        defer { try? FileManager.default.removeItem(at: dir) }
        let writer = SeamlessAudioSegmentWriter(segmentsDir: dir, maxSegmentSeconds: 600)
        var frames = 0
        writer.onPCM16kFrame = { samples, _, _ in
            if !samples.isEmpty { frames += 1 }
        }
        writer.startStreamOnly()
        let fmt = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 16_000, channels: 1, interleaved: false)!
        let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: 1600)!
        buf.frameLength = 1600
        writer.append(buffer: buf, now: Date())
        writer.flushForTesting()
        writer.stopStreamOnly()

        XCTAssertEqual(frames, 1)
        let files = (try? FileManager.default.contentsOfDirectory(atPath: dir.path)) ?? []
        XCTAssertTrue(files.isEmpty, "单句临时对讲旁路绝不能在 Segments 目录留下任何 24h 录音段")

        // 5) 回归：安静房间轻声说话（-35 dB）仍视为说话。
        let cfg = WatchRaiseToSpeakConfig()
        XCTAssertLessThanOrEqual(cfg.keepThreshold(ambientFloorDB: -52), -36, "安静房间里 -35 dB 轻声说话必须保持收音不中断")
        XCTAssertGreaterThan(cfg.keepThreshold(ambientFloorDB: -32), -28, "嘈杂环境续听门限必须高于环境底噪，避免卡死")

        // 6) 回归：手表锁屏唤醒内联短语音（sendMessage）写入、回调与幂等去重
        let recvDir = makeTempDir()
        defer { try? FileManager.default.removeItem(at: recvDir) }
        let receiver = WatchReceiver(dir: recvDir)
        let exp = expectation(description: "收到手表内联音频即刻唤醒回调")
        var deliveredCount = 0
        var deliveredSource = ""
        var deliveredURL: URL?
        receiver.onUtteranceFile = { url, _, source, _ in
            deliveredCount += 1
            deliveredSource = source
            XCTAssertTrue(FileManager.default.fileExists(atPath: url.path))
            deliveredURL = url
        }
        let sampleAudio = Data([0x00, 0x00, 0x00, 0x18, 0x66, 0x74, 0x79, 0x70])
        let payload: [String: Any] = [
            WatchTransfer.utteranceClip: true,
            WatchTransfer.utteranceAudioData: sampleAudio,
            WatchTransfer.utteranceId: "utt-lockwake-01",
            WatchTransfer.utteranceSource: "raise_to_speak",
            WatchTransfer.utteranceSensorSummary: "心率 72",
        ]
        XCTAssertTrue(receiver.handleInlineUtteranceIfPresent(payload))
        // 相同 utteranceId 重复到达时应幂等去重，绝不重复发给虹夏
        XCTAssertTrue(receiver.handleInlineUtteranceIfPresent(payload))
        DispatchQueue.main.async { exp.fulfill() }
        wait(for: [exp], timeout: 2.0)
        let preserved = try XCTUnwrap(deliveredURL)
        defer { try? FileManager.default.removeItem(at: preserved) }
        XCTAssertEqual(try Data(contentsOf: preserved), sampleAudio)
        XCTAssertEqual(deliveredCount, 1)
        XCTAssertEqual(deliveredSource, "raise_to_speak")
        XCTAssertEqual(WatchTransfer.watchDirectServer, "watchDirectServer")
        XCTAssertEqual(WatchTransfer.watchDirectSession, "watchDirectSession")
        XCTAssertEqual(WatchTransfer.watchDirectAPIKey, "watchDirectAPIKey")

        // 7) 回归：严格区分「低头看一眼时间」与「抬到嘴边说话」，防止抬腕误触耗电与费 token
        XCTAssertFalse(WatchRaiseToSpeakConfig.isNearMouthPose(gravityX: 0.20, gravityY: 0.35, gravityZ: -0.90), "平举/低头看时间不应触发嘴前态")
        XCTAssertTrue(WatchRaiseToSpeakConfig.isNearMouthPose(gravityX: 0.25, gravityY: 0.80, gravityZ: -0.52), "明显竖起靠近嘴边才进入嘴前态")
        XCTAssertGreaterThanOrEqual(cfg.triggerThreshold(ambientFloorDB: -52), -23.0, "近场触发声压门限需过滤远处环境声")
    }

    func testWatchDoubleTapAlwaysPrioritizesTalk() {
        XCTAssertEqual(
            WatchRaiseToSpeakConfig.doubleTapTalkAction(isCapturing: false, isSending: false),
            .startTalk,
            "空闲或预备态双指互点应始终优先开启虹夏对讲"
        )
        XCTAssertEqual(
            WatchRaiseToSpeakConfig.doubleTapTalkAction(isCapturing: true, isSending: false),
            .finishCapture,
            "收音中双指互点应立即结束并发送"
        )
        XCTAssertEqual(
            WatchRaiseToSpeakConfig.doubleTapTalkAction(isCapturing: false, isSending: true),
            .ignore,
            "发送中双指互点应防重忽略"
        )
    }

    func testWatchAutomaticEndReasonsAllowNaturalPauses() {
        let config = WatchRaiseToSpeakConfig()
        for isManual in [false, true] {
            XCTAssertNil(config.frameEndReason(isManual: isManual, elapsed: 28, silentFor: 2.3, speechDurationSec: 25))
            XCTAssertEqual(config.frameEndReason(isManual: isManual, elapsed: 28, silentFor: 2.4, speechDurationSec: 25), .silence)
            XCTAssertEqual(config.frameEndReason(isManual: isManual, elapsed: 60, silentFor: 0, speechDurationSec: 55), .timeout)
        }
        XCTAssertNil(config.frameEndReason(isManual: true, elapsed: 4.9, silentFor: 4.9, speechDurationSec: 0))
        XCTAssertEqual(config.frameEndReason(isManual: true, elapsed: 5, silentFor: 5, speechDurationSec: 0), .silence)
    }

    @MainActor
    func testWatchDimDuringRaiseDetectionKeepsMicAndRecordsAfterWristLowers() async {
        let talk = WatchRaiseToSpeakEngine(config: .init(minSpeechFrames: 1))
        let oldAutoRaise = UserDefaults.standard.object(forKey: WatchRaiseToSpeakEngine.autoRaiseKey)
        defer { UserDefaults.standard.set(oldAutoRaise, forKey: WatchRaiseToSpeakEngine.autoRaiseKey) }
        talk.autoRaiseEnabled = true
        var micRequests: [Bool] = []
        talk.onNeedTempMic = { micRequests.append($0) }
        let ready = expectation(description: "录到暗屏后继续说的声音")
        talk.onCaptureDropped = { message in
            XCTFail(message)
            ready.fulfill()
        }
        talk.onUtteranceReady = { url, _, source in
            defer { try? FileManager.default.removeItem(at: url) }
            XCTAssertEqual(source, .raiseToSpeak)
            XCTAssertGreaterThan((try? AVAudioFile(forReading: url).length) ?? 0, 24_000)
            ready.fulfill()
        }
        talk.setScreenActive(true, recordingActive: false)
        talk.updateWristPose(nearMouth: true)
        let now = Date()
        let speech = [Float](repeating: 0.2, count: 16_000)
        talk.ingestPCM16k(samples: speech, db: -14, now: now)
        // 主线程还没发布 capturing，暗屏仍必须看见音频队列里的截片。
        XCTAssertEqual(talk.phase, .armed)
        talk.setScreenActive(false, recordingActive: false)
        XCTAssertEqual(micRequests, [true])
        let silence = [Float](repeating: 0, count: 1_600)
        talk.ingestPCM16k(samples: silence, db: -80, now: now.addingTimeInterval(1.2))
        talk.ingestPCM16k(samples: speech, db: -14, now: now.addingTimeInterval(2.0))
        talk.ingestPCM16k(samples: silence, db: -80, now: now.addingTimeInterval(4.5))
        await fulfillment(of: [ready], timeout: 3)
        XCTAssertEqual(micRequests, [true, false])
    }

    @MainActor
    func testWatchTemporaryCaptureContinuesAcrossInputFormatChange() async throws {
        let dir = makeTempDir()
        defer { try? FileManager.default.removeItem(at: dir) }
        let talk = WatchRaiseToSpeakEngine()
        let writer = SeamlessAudioSegmentWriter(segmentsDir: dir, maxSegmentSeconds: 600)
        writer.onPCM16kFrame = { samples, db, now in
            talk.ingestPCM16k(samples: samples, db: db, now: now)
        }
        let ready = expectation(description: "引擎恢复前后的声音在同一条截片里")
        talk.onCaptureDropped = { message in
            XCTFail(message)
            ready.fulfill()
        }
        talk.onUtteranceReady = { url, _, _ in
            defer { try? FileManager.default.removeItem(at: url) }
            XCTAssertGreaterThan((try? AVAudioFile(forReading: url).length) ?? 0, 12_000)
            ready.fulfill()
        }
        writer.startStreamOnly()
        talk.beginManualCapture()
        for sampleRate in [16_000.0, 48_000.0] {
            let format = try XCTUnwrap(AVAudioFormat(standardFormatWithSampleRate: sampleRate, channels: 1))
            let frameCount = AVAudioFrameCount(sampleRate / 2)
            let buffer = try XCTUnwrap(AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frameCount))
            buffer.frameLength = frameCount
            try XCTUnwrap(buffer.floatChannelData?[0]).update(repeating: 0.2, count: Int(frameCount))
            writer.append(buffer: buffer)
        }
        writer.stopStreamOnly()
        talk.finishCapture()
        await fulfillment(of: [ready], timeout: 3)
        XCTAssertTrue(try FileManager.default.contentsOfDirectory(atPath: dir.path).isEmpty)
    }

    @MainActor
    func testWatchInterruptionAndFailedRestartSendRecordedAudio() async {
        for reason: WatchRaiseToSpeakConfig.EndReason in [.interruption, .stalled] {
            let talk = WatchRaiseToSpeakEngine()
            let ready = expectation(description: "\(reason) 仍交付之前录到的声音")
            talk.onCaptureDropped = { message in
                XCTFail(message)
                ready.fulfill()
            }
            talk.onUtteranceReady = { url, _, source in
                defer { try? FileManager.default.removeItem(at: url) }
                XCTAssertEqual(source, .manualTalk)
                XCTAssertGreaterThan((try? AVAudioFile(forReading: url).length) ?? 0, 0)
                ready.fulfill()
            }
            talk.beginManualCapture()
            talk.ingestPCM16k(samples: [Float](repeating: 0.2, count: 8_000), db: -14, now: .now)
            talk.finishCapture(reason: reason)
            await fulfillment(of: [ready], timeout: 3)
        }
    }

    @MainActor
    func testWatchShortInterruptedCaptureShowsRetryHint() async {
        let talk = WatchRaiseToSpeakEngine()
        let dropped = expectation(description: "中断时不足一句的录音会提示重说")
        talk.onCaptureDropped = { message in
            XCTAssertEqual(message, "没听清，再说一句")
            dropped.fulfill()
        }
        talk.onUtteranceReady = { _, _, _ in XCTFail("不应发送过短录音") }
        talk.beginManualCapture()
        talk.ingestPCM16k(samples: [Float](repeating: 0.2, count: 1_600), db: -14, now: .now)
        talk.finishCapture(reason: .interruption)
        await fulfillment(of: [dropped], timeout: 3)
        XCTAssertEqual(talk.phase, .idle)
    }

    @MainActor
    func testWatchFrameStallAllowsColdStartBeforeFirstFrame() async throws {
        let talk = WatchRaiseToSpeakEngine()
        defer { talk.cancelCapture() }
        let dropped = expectation(description: "首帧晚到后，重新按帧间隔判停流")
        talk.onCaptureDropped = { message in
            XCTAssertEqual(message, "没听清，再说一句")
            dropped.fulfill()
        }
        talk.beginManualCapture()
        let startedAt = Date.now
        try await Task.sleep(for: .seconds(4))
        XCTAssertEqual(talk.phase, .capturing(.manualTalk))
        let firstFrameAt = ContinuousClock.now
        // 静音也算收到帧，用采样时间避开手动对讲的 5 秒静音收口。
        talk.ingestPCM16k(samples: [Float](repeating: 0, count: 1_600), db: -80, now: startedAt.addingTimeInterval(4))
        await fulfillment(of: [dropped], timeout: 5)
        XCTAssertGreaterThanOrEqual(firstFrameAt.duration(to: .now), .seconds(3))
        XCTAssertEqual(talk.phase, .idle)
    }

    @MainActor
    func testWatchFrameStallFinalizesWithoutAnotherFrame() async {
        let talk = WatchRaiseToSpeakEngine(config: .init(maxFrameGapSec: 0.2))
        let ready = expectation(description: "停流后没有新帧也会交付截片")
        talk.onCaptureDropped = { message in
            XCTFail(message)
            ready.fulfill()
        }
        var sentID = ""
        talk.onUtteranceReady = { url, id, _ in
            sentID = id
            try? FileManager.default.removeItem(at: url)
            ready.fulfill()
        }
        talk.beginManualCapture()
        talk.ingestPCM16k(samples: [Float](repeating: 0.2, count: 8_000), db: -14, now: .now)
        await fulfillment(of: [ready], timeout: 3)
        XCTAssertEqual(talk.phase, .sending)
        talk.completeSending(clipID: "old")
        talk.autoRaiseEnabled = true
        talk.setScreenActive(true, recordingActive: true)
        talk.updateWristPose(nearMouth: true)
        for _ in 0..<20 {
            talk.ingestPCM16k(samples: [Float](repeating: 0.2, count: 800), db: -12, now: .now.addingTimeInterval(20))
        }
        talk.updateWristPose(nearMouth: false)
        await Task.yield()
        XCTAssertEqual(talk.phase, .sending)
        talk.completeSending(clipID: sentID)
        XCTAssertEqual(talk.phase, .idle)
    }

    @MainActor
    func testPhoneVoiceShortcutIsConsumedOnceWhenActive() throws {
        let suite = "hibi.tests.control.\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        XCTAssertTrue(SpeakToNijikaIntent.openAppWhenRun)
        let key = "hibi.pendingControlAction"
        // 冷启动时先保存，激活后消费。前台收到同一个动作仍能重新消费一次。
        defaults.set(SpeakToNijikaIntent.pendingAction, forKey: key)
        XCTAssertNil(RootView.takePendingControlAction(from: defaults, isActive: false))
        XCTAssertEqual(RootView.takePendingControlAction(from: defaults, isActive: true), "quick-capture")
        XCTAssertNil(RootView.takePendingControlAction(from: defaults, isActive: true))
        defaults.set(SpeakToNijikaIntent.pendingAction, forKey: key)
        XCTAssertEqual(RootView.takePendingControlAction(from: defaults, isActive: true), "quick-capture")
        XCTAssertNil(RootView.takePendingControlAction(from: defaults, isActive: true))
    }

    @MainActor
    func testPhoneVoiceShortcutNotifiesForegroundAfterStoringAction() async throws {
        let defaults = try XCTUnwrap(UserDefaults(suiteName: SharedSpaceConstants.appGroupID))
        let key = "hibi.pendingControlAction"
        let previous = defaults.object(forKey: key)
        defer { defaults.set(previous, forKey: key) }
        let received = expectation(forNotification: SpeakToNijikaIntent.didQueueAction, object: nil) { _ in
            UserDefaults(suiteName: SharedSpaceConstants.appGroupID)?.string(forKey: key) == "quick-capture"
        }

        _ = try await SpeakToNijikaIntent().perform()

        await fulfillment(of: [received], timeout: 1)
    }

    @MainActor
    func testPhoneVoiceShortcutSelectsMainThreadAndItsDraft() async {
        let life = HakoniwaModel()
        let main = ChatThreadSummary(id: 1, title: "主对话", pin: "main")
        life.pinnedThreads = [main]
        life.currentThread = ChatThreadSummary(id: 2, title: "次对话")
        life.draft = "次对话的草稿"
        life.draftsByThread[main.id] = "主对话的草稿"

        await life.openMainThread(loadMessagesInBackground: true)

        XCTAssertEqual(life.currentThread?.id, main.id)
        XCTAssertEqual(life.draft, "主对话的草稿")
        XCTAssertEqual(life.destination, .chat)
        XCTAssertEqual(life.draftsByThread[2], "次对话的草稿")
    }

    func testVoiceAudioUploaderDefersUploadWhenWifiOnlyOnCellular() async throws {
        let rootDir = makeTempDir()
        defer { try? FileManager.default.removeItem(at: rootDir) }
        let store = await MainActor.run { Store(root: rootDir) }
        let recDir = await MainActor.run { store.recordingsDir }
        let start = date("2026-11-26T01:00:00Z")
        let end = date("2026-11-26T01:10:00Z")

        let speechSeg = Segment(id: "watch-wifi-only", device: .watch, startedAt: start, endedAt: end, fileName: "watch-wifi-only.m4a", flagged: false)
        let speechFile = recDir.appendingPathComponent(speechSeg.fileName)
        try Data([0x00, 0x00, 0x00, 0x1C, 0x66, 0x74, 0x79, 0x70]).write(to: speechFile)
        await MainActor.run { store.add(speechSeg) }

        let cfg = URLSessionConfiguration.ephemeral
        cfg.protocolClasses = [MockVoiceURLProtocol.self]
        let api = try APIClient(server: "https://hakoniwa.example.com", key: "hk_test", session: URLSession(configuration: cfg))
        var networkCalls = 0
        MockVoiceURLProtocol.handler = { req in
            networkCalls += 1
            return (HTTPURLResponse(url: req.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(#"{"ok":true}"#.utf8))
        }

        // 外出蜂窝网（allowUpload: false）：本地 VAD 照常标出有人声，但 0 流量上传，原音安全留存待连 Wi-Fi 补传
        try await VoiceAudioUploader.processPending(store: store, api: api, allowUpload: false) { _, _ in
            .hasSpeech(speechSeconds: 18.0)
        }
        XCTAssertEqual(networkCalls, 0, "仅 Wi-Fi 模式下外出蜂窝网绝不能消耗流量上传 24h 录音")
        await MainActor.run {
            let seg = store.segments.first { $0.id == "watch-wifi-only" }!
            XCTAssertTrue(seg.vadChecked)
            XCTAssertFalse(seg.uploaded)
            XCTAssertTrue(seg.needsUpload)
            XCTAssertTrue(FileManager.default.fileExists(atPath: speechFile.path))
        }
    }

    // MARK: - 表盘切换兼容与动态主槽优先级

    func testWatchFaceStylesAndContextResolverPriority() throws {
        let styles = WatchFaceStyle.allCases
        XCTAssertEqual(styles.map(\.rawValue), ["modular","sunNumerals","solarHorizon","seaside","fold","vinyl","luna","fuji"])
        XCTAssertEqual(styles.suffix(5).map(\.title), ["海街","折页","落针","望月","赤富士"])
        for style in styles {
            XCTAssertEqual(WatchFaceStyle(rawValue: style.rawValue), style)
        }
        XCTAssertEqual(WatchFaceStyle.modular.title, "极境模块")
        XCTAssertEqual(WatchFaceStyle.sunNumerals.title, "悬日精修")
        XCTAssertEqual(WatchFaceStyle.solarHorizon.title, "日轨禅石")

        // 旧版 WatchFocusSnapshot JSON 不含 totalSeconds 时仍向后兼容解码
        let legacyJSON = Data(#"{"sessionId":"f1","kind":"start_25m","title":"写论文","targetAt":2000}"#.utf8)
        let decodedFocus = try JSONDecoder().decode(WatchFocusSnapshot.self, from: legacyJSON)
        XCTAssertNil(decodedFocus.totalSeconds)
        XCTAssertEqual(decodedFocus.remainingProgress(at: Date(timeIntervalSince1970: 1250)), 0.5, accuracy: 0.01)

        let now = Date(timeIntervalSince1970: 1000)
        let activeFocus = WatchFocusSnapshot(sessionId: "f2", kind: "start_departure", title: "准备出门", targetAt: 1600, totalSeconds: 1800)
        let decision = WatchDecisionCard(id: "d1", kind: "apple_pay", title: "7-11 ¥860", detail: "个人还是煤炉代购？", confirmLabel: "个人", secondaryLabel: "代购")

        // 1. 进行中倒计时最高优先级，带进度
        let c1 = WatchFaceContextResolver.resolve(now: now, focus: activeFocus, topDecision: decision, schedule: "15:00 及川研组会", rainHint: "19点有雨", latestReply: "记得带伞")
        XCTAssertEqual(c1?.leading, "10:00")
        XCTAssertEqual(c1?.title, "准备出门")
        XCTAssertEqual(c1?.isFocus, true)
        XCTAssertEqual(c1?.progress ?? 0, 1.0 / 3.0, accuracy: 0.01)

        // 2. 无专注时，待拍板卡优先于普通日程
        let c2 = WatchFaceContextResolver.resolve(now: now, focus: nil, topDecision: decision, schedule: "15:00 及川研组会", rainHint: "19点有雨", latestReply: "记得带伞")
        XCTAssertEqual(c2?.leading, "分账")
        XCTAssertEqual(c2?.title, "7-11 ¥860")

        // 3. 日程自动拆时间+标题，并把降雨提示压入副行
        let c3 = WatchFaceContextResolver.resolve(now: now, focus: nil, topDecision: nil, schedule: "15:00 及川研组会\n63号馆", rainHint: "19点有雨", latestReply: "记得带伞")
        XCTAssertEqual(c3?.leading, "15:00")
        XCTAssertEqual(c3?.title, "及川研组会 63号馆")
        XCTAssertEqual(c3?.subtitle, "19点有雨")

        // 4. 无日程无降雨时展示虹夏最新短回复
        let c4 = WatchFaceContextResolver.resolve(now: now, focus: nil, topDecision: nil, schedule: nil, rainHint: nil, latestReply: "下午三点别忘了带笔记本")
        XCTAssertEqual(c4?.leading, "虹夏")
        XCTAssertEqual(c4?.title, "下午三点别忘了带笔记本")

        // 5. 步数简写格式
        XCTAssertEqual(WatchFaceContextResolver.formatSteps(6240), "6.2k步")
        XCTAssertEqual(WatchFaceContextResolver.formatSteps(850), "850步")
        XCTAssertNil(WatchFaceContextResolver.formatSteps(0))
    }

    func testWristPrioritiesPrivacyAndExpiration() {
        let now = Date(timeIntervalSince1970: 10000)
        func card(_ age: Double, _ until: Double, dimmed: Bool = false) -> WatchFaceContextCard? {
            WatchFaceContextResolver.resolve(now: now, focus: nil, topDecision: nil,
                schedule: "15:00 组会", rainHint: nil, latestReply: "私人消息",
                replyAt: now.addingTimeInterval(-age), appointment: now.addingTimeInterval(until),
                dimmed: dimmed)
        }
        XCTAssertEqual(card(44, 600)?.destination, .talk)
        XCTAssertEqual(card(45, 600)?.destination, .agenda)
        XCTAssertEqual(card(45, 600)?.title, "组会")
        XCTAssertEqual(card(45, 600)?.leading, "10分后")
        XCTAssertEqual(card(3, 600, dimmed: true)?.title, "日程")
        XCTAssertEqual(card(60, 901)?.leading, "15:00")
        XCTAssertNil(card(46, -1))
    }

    func testWristHistoryIsBoundedAndDeduplicated() throws {
        var entries: [WristEntry] = []
        for i in 0...30 {
            let entry = WristEntry(id: "\(i)", date: Date(timeIntervalSince1970: Double(i)), kind: .reply, text: "回复")
            entries = WristEntry.inserting(entry, into: entries)
        }
        var first = try XCTUnwrap(entries.first)
        first.text = "已更新"
        entries = WristEntry.inserting(first, into: entries)
        XCTAssertEqual(entries.count, 20)
        XCTAssertEqual(entries.first?.text, "已更新")
        XCTAssertEqual(entries.last?.id, "11")
        XCTAssertEqual(Set(entries.map(\.id)).count, entries.count)
        entries = WristEntry.inserting(.init(id: "memo", date: .distantPast, kind: .memo, text: "不能丢"), into: entries)
        XCTAssertEqual(entries.last?.text, "不能丢")
        XCTAssertEqual(entries.count, 21)
        XCTAssertEqual(try JSONDecoder().decode([WristEntry].self, from: JSONEncoder().encode(entries)), entries)
    }

    private static func readRequestBody(_ request: URLRequest) -> Data {
        if let d = request.httpBody { return d }
        guard let stream = request.httpBodyStream else { return Data() }
        stream.open()
        defer { stream.close() }
        var out = Data()
        var buf = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let n = stream.read(&buf, maxLength: buf.count)
            if n > 0 { out.append(buf, count: n) } else { break }
        }
        return out
    }
}

private final class MockVoiceURLProtocol: URLProtocol {
    static var handler: ((URLRequest) throws -> (HTTPURLResponse, Data))?

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let handler = Self.handler else {
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
            return
        }
        do {
            let (resp, data) = try handler(request)
            client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}
}
