import Foundation

struct VoiceAudioUploadAck: Equatable {
    var archivedToDrive: Bool

    static func parse(from data: Data) -> VoiceAudioUploadAck {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return VoiceAudioUploadAck(archivedToDrive: false)
        }
        if let b = obj["archived_to_drive"] as? Bool
            ?? obj["archivedToDrive"] as? Bool
            ?? obj["gdrive_archived"] as? Bool
            ?? obj["archived"] as? Bool {
            return VoiceAudioUploadAck(archivedToDrive: b)
        }
        if let gd = obj["gdrive"] as? [String: Any],
           let b = gd["archived"] as? Bool ?? gd["uploaded"] as? Bool {
            return VoiceAudioUploadAck(archivedToDrive: b)
        }
        return VoiceAudioUploadAck(archivedToDrive: false)
    }
}

/// `GET /api/connectors/voice-status` 响应模型（兼容嵌套 `today` / `gdrive` 与扁平字段）
struct VoiceConnectorStatus: Equatable {
    var todayTotal: Int = 0
    var todayWatch: Int = 0
    var todayPhone: Int = 0
    var todayFiltered: Int = 0
    var todayArchived: Int = 0
    /// `false` 代表后端尚未写通 Google Drive，需温和提醒重连；`nil` 代表未知/未返回不告警
    var gdriveWritable: Bool? = nil

    static func parse(from data: Data) -> VoiceConnectorStatus? {
        guard let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return nil
        }
        let today = (root["today"] as? [String: Any]) ?? root
        let byDevice = (today["by_device"] as? [String: Any]) ?? (root["by_device"] as? [String: Any]) ?? [:]

        let watch = Self.intVal(today, keys: ["watch", "watch_segments", "watch_count", "today_watch"])
            ?? Self.intVal(byDevice, keys: ["箱庭手表", "手表", "watch"])
            ?? 0
        let phone = Self.intVal(today, keys: ["phone", "phone_segments", "phone_count", "today_phone"])
            ?? Self.intVal(byDevice, keys: ["箱庭手机", "手机", "phone"])
            ?? 0
        let explicitTotal = Self.intVal(today, keys: ["today_chunks", "total", "count", "segments", "total_segments", "today_segments"])
            ?? Self.intVal(root, keys: ["today_chunks", "total", "count"])
        let total = max(explicitTotal ?? (watch + phone), watch + phone)

        let archived = Self.intVal(today, keys: ["today_archived_chunks", "archived", "archived_to_drive", "gdrive_archived", "drive_archived", "today_archived"])
            ?? Self.intVal(root, keys: ["today_archived_chunks", "archived_today", "archived_to_drive", "gdrive_archived"])
            ?? 0
        let filtered = Self.intVal(today, keys: ["filtered", "silent_filtered", "filtered_silence", "today_filtered"])
            ?? Self.intVal(root, keys: ["filtered_today", "silent_filtered"])
            ?? 0

        var writable: Bool? = nil
        if let gdrive = root["gdrive"] as? [String: Any], let w = gdrive["writable"] as? Bool {
            writable = w
        } else if let w = root["writable"] as? Bool {
            writable = w
        } else if let w = root["gdrive_writable"] as? Bool {
            writable = w
        }

        return VoiceConnectorStatus(
            todayTotal: total,
            todayWatch: watch,
            todayPhone: phone,
            todayFiltered: filtered,
            todayArchived: archived,
            gdriveWritable: writable
        )
    }

    private static func intVal(_ dict: [String: Any], keys: [String]) -> Int? {
        for k in keys {
            if let v = dict[k] as? Int { return v }
            if let n = dict[k] as? NSNumber { return n.intValue }
        }
        return nil
    }
}

/// 手机端语音流水线：离线 VAD 滤除纯静音 → 有效语音原音直传 `POST /api/connectors/voice-audio`。
enum VoiceAudioUploader {
    typealias VADAnalyzer = (URL, Bool) async -> SpeechActivityResult

    static func makeUploadURL(
        baseServer: URL,
        segment: Segment,
        ext: String = ".m4a",
        tz: TimeZone = .current
    ) throws -> URL {
        let baseStr = baseServer.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard var components = URLComponents(string: baseStr + "/api/connectors/voice-audio") else {
            throw APIError.notConfigured
        }
        let normalizedExt = ext.hasPrefix(".") ? ext : "." + ext
        var items = [
            URLQueryItem(name: "id", value: segment.id),
            URLQueryItem(name: "device", value: segment.device.connectorName),
            URLQueryItem(name: "started_at", value: TimeFmt.iso(segment.startedAt, tz: tz)),
            URLQueryItem(name: "ended_at", value: TimeFmt.iso(segment.endedAt, tz: tz)),
            URLQueryItem(name: "flagged", value: segment.flagged ? "true" : "false"),
            URLQueryItem(name: "ext", value: normalizedExt),
        ]
        if !segment.bookmarks.isEmpty {
            let formatted = segment.bookmarks.map { String(format: "%.1f", max(0, $0)) }.joined(separator: ",")
            items.append(URLQueryItem(name: "bookmarks", value: formatted))
        }
        components.queryItems = items
        // 将时区偏移中的 `+` 显式编码为 `%2B`，防止服务端 query 解析器把 `+` 误转为空格
        components.percentEncodedQuery = components.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
        guard let url = components.url else {
            throw APIError.notConfigured
        }
        return url
    }

    @MainActor
    private static var isProcessing = false

    @MainActor
    static func processPending(
        store: Store,
        api: APIClient?,
        allowUpload: Bool = true,
        tz: TimeZone = .current,
        vad: @escaping VADAnalyzer = { url, flagged in
            await SpeechActivityDetector.analyze(url: url, flagged: flagged)
        }
    ) async throws {
        guard !isProcessing else { return }
        isProcessing = true
        defer { isProcessing = false }

        // 1) 离线 VAD 滤静音（无需网络即可在本地立即清理空段，外出开仅 Wi-Fi 上传时也能即时省手机空间）
        let vadCandidates = store.segments.filter(\.needsVAD)
        for seg in vadCandidates {
            let url = store.audioURL(seg)
            guard FileManager.default.fileExists(atPath: url.path) else {
                store.update(segment: seg.id) {
                    $0.audioDeleted = true
                    $0.lastError = "原音文件不见了"
                }
                continue
            }
            let outcome = await vad(url, seg.flagged)
            switch outcome {
            case .silent, .nonSpeech:
                store.markFilteredSilence(segmentID: seg.id, tz: tz)
            case let .hasSpeech(seconds):
                store.update(segment: seg.id) {
                    $0.vadChecked = true
                    $0.filteredOut = false
                    $0.speechSeconds = seconds
                    $0.lastError = nil
                }
            }
        }

        // 2) 仅在允许上传时（如开启「仅 Wi-Fi 上传」且已连上 Wi-Fi）直传有人声/重点标记的 24h 原音段
        guard allowUpload else { return }
        let uploadCandidates = store.segments.filter(\.needsUpload)
        guard !uploadCandidates.isEmpty else { return }
        guard let api else { throw APIError.notConfigured }

        var firstUploadError: Error?
        for seg in uploadCandidates {
            let url = store.audioURL(seg)
            guard FileManager.default.fileExists(atPath: url.path) else {
                store.update(segment: seg.id) {
                    $0.audioDeleted = true
                    $0.lastError = "原音文件不见了"
                }
                continue
            }
            let ext = url.pathExtension.isEmpty ? ".m4a" : ".\(url.pathExtension.lowercased())"
            do {
                let respData = try await api.uploadAudio(segment: seg, fileURL: url, ext: ext, tz: tz)
                let ack = VoiceAudioUploadAck.parse(from: respData)
                store.markAudioUploaded(segmentID: seg.id, version: seg.version, archivedToDrive: ack.archivedToDrive)
            } catch {
                // 断网或服务端报错：保留原音文件在队列中，下次自动重试
                store.update(segment: seg.id) {
                    $0.uploadFailures += 1
                    $0.lastError = error.localizedDescription
                }
                if firstUploadError == nil {
                    firstUploadError = error
                }
            }
        }

        if let firstUploadError {
            throw firstUploadError
        }
    }

    static func fetchStatus(api: APIClient) async -> VoiceConnectorStatus? {
        guard let data = try? await api.get("api/connectors/voice-status", timeout: 15) else {
            return nil
        }
        return VoiceConnectorStatus.parse(from: data)
    }
}
