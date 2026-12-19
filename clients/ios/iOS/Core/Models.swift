import Foundation

enum RecDevice: String, Codable {
    case watch = "手表"
    case phone = "手机"

    /// 上传给 `POST /api/connectors/voice-audio` 的规范设备标识
    var connectorName: String {
        switch self {
        case .watch: return "箱庭手表"
        case .phone: return "箱庭手机"
        }
    }

    init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        switch raw {
        case "手表", "箱庭手表", "watch":
            self = .watch
        case "手机", "箱庭手机", "phone":
            self = .phone
        default:
            throw DecodingError.dataCorrupted(
                .init(codingPath: decoder.codingPath, debugDescription: "未知录音设备: \(raw)")
            )
        }
    }
}

/// 一段录音（默认 10 分钟）。先在手机本地跑离线 VAD 滤除纯静音，有人声或打星标的原音加密上传「箱庭」并归档网盘。
struct Segment: Codable, Identifiable, Equatable {
    var id: String
    var device: RecDevice
    var startedAt: Date
    var endedAt: Date
    var fileName: String
    var flagged: Bool = false
    /// 相对本段起点的秒级重点书签（如 `[142.3, 385.1]`）
    var bookmarks: [Double] = []
    var lang: String = ""
    /// 兼容历史版本的旧字段（新流水线直接上传原音，不再跑本机粗转写）
    var transcript: String? = nil
    var transcribeFailures: Int = 0
    /// 是否已完成本机 `SoundAnalysis` 离线语音活动检测
    var vadChecked: Bool = false
    /// 本机 VAD 判定为纯静音或无人声并已滤除清理
    var filteredOut: Bool = false
    /// 检出的有效说话秒数
    var speechSeconds: Double? = nil
    /// 后端确认已归档至 Google Drive
    var archivedToDrive: Bool = false
    var uploadFailures: Int = 0
    var lastError: String? = nil
    /// 每改一次（如切换星标）加 1；上传成功后把 uploadedVersion 追上来
    var version: Int = 1
    var uploadedVersion: Int = 0
    var audioDeleted: Bool = false

    init(
        id: String,
        device: RecDevice,
        startedAt: Date,
        endedAt: Date,
        fileName: String,
        flagged: Bool = false,
        bookmarks: [Double] = [],
        lang: String = "",
        transcript: String? = nil,
        transcribeFailures: Int = 0,
        vadChecked: Bool = false,
        filteredOut: Bool = false,
        speechSeconds: Double? = nil,
        archivedToDrive: Bool = false,
        uploadFailures: Int = 0,
        lastError: String? = nil,
        version: Int = 1,
        uploadedVersion: Int = 0,
        audioDeleted: Bool = false
    ) {
        self.id = id
        self.device = device
        self.startedAt = startedAt
        self.endedAt = endedAt
        self.fileName = fileName
        self.flagged = flagged
        self.bookmarks = bookmarks
        self.lang = lang
        self.transcript = transcript
        self.transcribeFailures = transcribeFailures
        self.vadChecked = vadChecked
        self.filteredOut = filteredOut
        self.speechSeconds = speechSeconds
        self.archivedToDrive = archivedToDrive
        self.uploadFailures = uploadFailures
        self.lastError = lastError
        self.version = version
        self.uploadedVersion = uploadedVersion
        self.audioDeleted = audioDeleted
    }

    private enum CodingKeys: String, CodingKey {
        case id, device, startedAt, endedAt, fileName, flagged, bookmarks, lang
        case transcript, transcribeFailures, vadChecked, filteredOut, speechSeconds
        case archivedToDrive, uploadFailures, lastError, version, uploadedVersion, audioDeleted
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        device = try c.decode(RecDevice.self, forKey: .device)
        startedAt = try c.decode(Date.self, forKey: .startedAt)
        endedAt = try c.decode(Date.self, forKey: .endedAt)
        fileName = try c.decode(String.self, forKey: .fileName)
        flagged = try c.decodeIfPresent(Bool.self, forKey: .flagged) ?? false
        bookmarks = try c.decodeIfPresent([Double].self, forKey: .bookmarks) ?? []
        lang = try c.decodeIfPresent(String.self, forKey: .lang) ?? ""
        transcript = try c.decodeIfPresent(String.self, forKey: .transcript)
        transcribeFailures = try c.decodeIfPresent(Int.self, forKey: .transcribeFailures) ?? 0
        vadChecked = try c.decodeIfPresent(Bool.self, forKey: .vadChecked) ?? (transcript != nil)
        filteredOut = try c.decodeIfPresent(Bool.self, forKey: .filteredOut) ?? (transcript == "" && !flagged)
        speechSeconds = try c.decodeIfPresent(Double.self, forKey: .speechSeconds)
        archivedToDrive = try c.decodeIfPresent(Bool.self, forKey: .archivedToDrive) ?? false
        uploadFailures = try c.decodeIfPresent(Int.self, forKey: .uploadFailures) ?? 0
        lastError = try c.decodeIfPresent(String.self, forKey: .lastError)
        version = try c.decodeIfPresent(Int.self, forKey: .version) ?? 1
        uploadedVersion = try c.decodeIfPresent(Int.self, forKey: .uploadedVersion) ?? 0
        audioDeleted = try c.decodeIfPresent(Bool.self, forKey: .audioDeleted) ?? false
    }

    var uploaded: Bool { uploadedVersion >= version && uploadedVersion > 0 }
    /// 尚未做 VAD 检测且未打重点标记的新录音段
    var needsVAD: Bool { !flagged && !vadChecked && !filteredOut && uploadedVersion == 0 && !audioDeleted }
    /// 没检测到人声且未打重点标记的片段，直接本地滤除不推给「箱庭」
    var isSilent: Bool { !flagged && filteredOut }
    /// 已通过 VAD（有人声）或打了重点标记、且原音尚在待上传队列中
    var needsUpload: Bool {
        guard !audioDeleted else { return false }
        guard !isSilent else { return false }
        guard flagged || vadChecked else { return false }
        return uploadedVersion < version
    }
}

/// 到过的一个地方（系统的到访记录）。只存地名和区域，不存经纬度。
struct Visit: Codable, Identifiable, Equatable {
    var id: String
    var arrivedAt: Date
    var departedAt: Date?
    var name: String
    var area: String
    var version: Int = 1
    var uploadedVersion: Int = 0

    var needsUpload: Bool { uploadedVersion < version }
}
