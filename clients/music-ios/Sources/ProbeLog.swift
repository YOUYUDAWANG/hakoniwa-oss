import Foundation
import OSLog

enum ProbeEvent: String, Codable, Sendable {
    case resolve, start, stallStart, stallEnd, seek, seekDone, finish, autoAdvance
    case interruptionStart, interruptionEnd, routeChange, networkChange, background, foreground
    case error, heartbeat, loginError, mediaReset
}

enum AppVisibility: String, Codable, Sendable {
    case foreground, background
}

struct ProbeError: Codable, Equatable, Sendable {
    let domain: String
    let code: Int

    init(_ error: Error) {
        let value = error as NSError
        switch value.domain {
        case NSURLErrorDomain, NSPOSIXErrorDomain, NSOSStatusErrorDomain, NSCocoaErrorDomain,
             "AVFoundationErrorDomain", "CoreMediaErrorDomain", "AVFAudioErrorDomain",
             MusicHTTPError.errorDomain, PlaybackError.errorDomain:
            domain = value.domain
        default:
            domain = "other"
        }
        code = value.code
    }
}

struct ProbeRecord: Encodable, Sendable {
    let time = Date()
    let event: ProbeEvent
    let songID: String?
    let suffix: String?
    let bitRate: Int?
    let variant: StreamVariant?
    let source: StreamSource?
    let host: String?
    let profile: StreamProfile?
    let resolveMS: Int?
    let startMS: Int?
    let seekMS: Int?
    let playerDuration: Double?
    let libraryDuration: Double?
    let position: Double
    let sampleRate: Double
    let outputPorts: [String]
    let network: NetworkKind
    let visibility: AppVisibility
    let error: ProbeError?

    init(event: ProbeEvent, song: Song?, target: StreamTarget?, duration: Double?, position: Double,
         sampleRate: Double, outputPorts: [String], network: NetworkKind, visibility: AppVisibility,
         profile: StreamProfile? = nil, resolveMS: Int? = nil, startMS: Int? = nil,
         seekMS: Int? = nil, error: Error? = nil) {
        self.event = event
        songID = song?.id
        suffix = song?.suffix
        bitRate = song?.bitRate
        variant = target?.variant
        source = target?.source
        host = target?.url.host
        self.profile = target?.profile ?? profile
        self.resolveMS = resolveMS ?? target?.resolutionMS
        self.startMS = startMS
        self.seekMS = seekMS
        playerDuration = duration.flatMap { $0.isFinite && $0 > 0 ? $0 : nil }
        libraryDuration = song.flatMap { $0.knownDuration > 0 ? $0.knownDuration : nil }
        self.position = position.isFinite ? position : 0
        self.sampleRate = sampleRate.isFinite ? sampleRate : 0
        self.outputPorts = outputPorts
        self.network = network
        self.visibility = visibility
        self.error = error.map(ProbeError.init)
    }
}

final class ProbeLog {
    /// Non-sandboxed macOS builds must NEVER write diagnostic logs into the user's `~/Documents/` folder
    /// (which may even sync to iCloud Drive). Route macOS logs under `~/Library/Caches/Yinqi/ProbeLogs`.
    static let defaultDirectory: URL = {
        #if os(macOS)
        let caches = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first
            ?? FileManager.default.temporaryDirectory
        return caches.appending(components: "Yinqi", "ProbeLogs")
        #else
        return URL.documentsDirectory
        #endif
    }()
    static var documents: URL { defaultDirectory }
    let directory: URL
    private let limit: Int
    private let diskWritesEnabled: Bool
    private let queue = DispatchQueue(label: "org.hakoniwa.yinqi.probe-log")
    private let logger = Logger(subsystem: "org.hakoniwa.yinqi", category: "probe")

    init(directory: URL = ProbeLog.defaultDirectory, limit: Int = 5_000_000, diskWritesEnabled: Bool? = nil) {
        self.directory = directory
        self.limit = limit
        if let diskWritesEnabled {
            self.diskWritesEnabled = diskWritesEnabled
        } else {
            #if DEBUG
            self.diskWritesEnabled = true
            #else
            self.diskWritesEnabled = UserDefaults.standard.bool(forKey: "yinqi.probe.diskLog")
            #endif
        }
    }

    func append(_ record: ProbeRecord) {
        append(record, echo: false)
    }

    func appendLoginFailure(_ failure: LoginFailure) {
        append(failure, echo: true)
    }

    private func append(_ record: some Encodable & Sendable, echo: Bool) {
        guard diskWritesEnabled || echo else { return }
        queue.async { [self] in
            do {
                let encoder = JSONEncoder()
                encoder.dateEncodingStrategy = .iso8601
                var line = try encoder.encode(record)
                if echo { NSLog("%@", String(decoding: line, as: UTF8.self)) }
                guard diskWritesEnabled else { return }
                line.append(0x0A)

                let files = FileManager.default
                try files.createDirectory(at: directory, withIntermediateDirectories: true)
                let current = directory.appending(component: "probe.jsonl")
                let previous = directory.appending(component: "probe.previous.jsonl")
                let size = (try? current.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
                if size > 0, size + line.count > limit {
                    if files.fileExists(atPath: previous.path) { try files.removeItem(at: previous) }
                    try files.moveItem(at: current, to: previous)
                }
                if files.fileExists(atPath: current.path) {
                    let file = try FileHandle(forWritingTo: current)
                    defer { try? file.close() }
                    try file.seekToEnd()
                    try file.write(contentsOf: line)
                } else {
                    try line.write(to: current, options: .atomic)
                }
            } catch {
                logger.error("无法追加摸底记录")
            }
        }
    }
}
