import Foundation

public enum MusicWidgetConstants {
    public static let appGroupID = ".org.hakoniwa.hakoniwa"
    public static let hostBundleID = "org.hakoniwa.hakoniwa"
    public static let widgetKind = "org.hakoniwa.hakoniwa.widget.music"
    public static let toggleControlKind = "org.hakoniwa.hakoniwa.control.music.toggle"
    public static let nextControlKind = "org.hakoniwa.hakoniwa.control.music.next"
    public static let commandNotificationName = ".org.hakoniwa.hakoniwa.music.command"

    public static let stateFilename = "music_state.json"
    public static let commandFilename = "music_command.json"
    public static let coverFilename = "music_cover.jpg"
}

public enum MusicWidgetAction: String, Codable, Sendable {
    case toggle
    case play
    case pause
    case next
    case previous
}

public struct MusicWidgetSnapshot: Codable, Equatable, Sendable {
    public var title: String
    public var artist: String
    public var album: String
    public var lyricLine: String
    public var isPlaying: Bool
    public var hasSong: Bool
    public var canPrevious: Bool
    public var canNext: Bool
    public var currentTime: Double
    public var duration: Double
    public var coverKey: String
    public var coverFilename: String?
    public var appRunning: Bool
    public var updatedAt: Date

    public init(
        title: String = "",
        artist: String = "",
        album: String = "",
        lyricLine: String = "",
        isPlaying: Bool = false,
        hasSong: Bool = false,
        canPrevious: Bool = true,
        canNext: Bool = true,
        currentTime: Double = 0,
        duration: Double = 0,
        coverKey: String = "",
        coverFilename: String? = nil,
        appRunning: Bool = false,
        updatedAt: Date = Date()
    ) {
        self.title = title
        self.artist = artist
        self.album = album
        self.lyricLine = lyricLine
        self.isPlaying = isPlaying
        self.hasSong = hasSong
        self.canPrevious = canPrevious
        self.canNext = canNext
        self.currentTime = currentTime
        self.duration = duration
        self.coverKey = coverKey
        self.coverFilename = coverFilename
        self.appRunning = appRunning
        self.updatedAt = updatedAt
    }

    public static let idle = MusicWidgetSnapshot()

    public static let placeholder = MusicWidgetSnapshot(
        title: "星座になれたら",
        artist: "結束バンド",
        album: "結束バンド",
        lyricLine: "君と集まって星座になれたら",
        isPlaying: true,
        hasSong: true,
        canPrevious: true,
        canNext: true,
        currentTime: 78,
        duration: 258,
        coverKey: "placeholder",
        coverFilename: nil,
        appRunning: true,
        updatedAt: Date()
    )

    public var effectivePlaying: Bool {
        hasSong && appRunning && isPlaying
    }

    public func estimatedCurrentTime(at now: Date = Date()) -> Double {
        guard hasSong else { return 0 }
        let base = max(0, currentTime)
        guard effectivePlaying else {
            return duration > 0 ? min(duration, base) : base
        }
        let elapsed = max(0, now.timeIntervalSince(updatedAt))
        let est = base + elapsed
        return duration > 0 ? min(duration, est) : est
    }

    public func progressFraction(at now: Date = Date()) -> Double {
        guard duration > 0 else { return 0 }
        return min(1, max(0, estimatedCurrentTime(at: now) / duration))
    }

    /// 播放态给 SwiftUI ProgressView(timerInterval:) 用，零后台刷新即可丝滑走进度。
    public func liveTimerInterval(at now: Date = Date()) -> ClosedRange<Date>? {
        guard effectivePlaying, duration > 1 else { return nil }
        let cur = estimatedCurrentTime(at: now)
        guard cur < duration - 0.5 else { return nil }
        let start = now.addingTimeInterval(-cur)
        let end = start.addingTimeInterval(duration)
        guard end > start else { return nil }
        return start...end
    }
}

public struct MusicWidgetCommand: Codable, Equatable, Sendable {
    public var id: String
    public var action: MusicWidgetAction
    public var createdAt: Date

    public init(id: String = UUID().uuidString, action: MusicWidgetAction, createdAt: Date = Date()) {
        self.id = id
        self.action = action
        self.createdAt = createdAt
    }
}

public final class MusicWidgetStore: @unchecked Sendable {
    public static let shared = MusicWidgetStore()

    private let baseURLProvider: () -> URL?
    private let encoder: JSONEncoder
    private let decoder: JSONDecoder

    public init(baseURLProvider: (() -> URL?)? = nil) {
        self.baseURLProvider = baseURLProvider ?? {
            FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: MusicWidgetConstants.appGroupID)
        }
        let enc = JSONEncoder()
        enc.dateEncodingStrategy = .secondsSince1970
        self.encoder = enc
        let dec = JSONDecoder()
        dec.dateDecodingStrategy = .secondsSince1970
        self.decoder = dec
    }

    public var containerURL: URL? {
        guard let url = baseURLProvider() else { return nil }
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url
    }

    public func loadSnapshot() -> MusicWidgetSnapshot {
        guard let dir = containerURL else { return .idle }
        let url = dir.appendingPathComponent(MusicWidgetConstants.stateFilename)
        guard let data = try? Data(contentsOf: url),
              let snap = try? decoder.decode(MusicWidgetSnapshot.self, from: data) else {
            return .idle
        }
        return snap
    }

    @discardableResult
    public func saveSnapshot(_ snapshot: MusicWidgetSnapshot) -> Bool {
        guard let dir = containerURL, let data = try? encoder.encode(snapshot) else { return false }
        let url = dir.appendingPathComponent(MusicWidgetConstants.stateFilename)
        do {
            try data.write(to: url, options: .atomic)
            return true
        } catch {
            return false
        }
    }

    public func loadCoverData(filename: String? = nil) -> Data? {
        guard let dir = containerURL else { return nil }
        let name = (filename?.isEmpty == false) ? filename! : MusicWidgetConstants.coverFilename
        return try? Data(contentsOf: dir.appendingPathComponent(name))
    }

    @discardableResult
    public func saveCoverData(_ data: Data) -> String? {
        guard let dir = containerURL else { return nil }
        let url = dir.appendingPathComponent(MusicWidgetConstants.coverFilename)
        do {
            try data.write(to: url, options: .atomic)
            return MusicWidgetConstants.coverFilename
        } catch {
            return nil
        }
    }

    public func clearCoverData() {
        guard let dir = containerURL else { return }
        try? FileManager.default.removeItem(at: dir.appendingPathComponent(MusicWidgetConstants.coverFilename))
    }

    /// 供 Widget Extension / ControlWidget 调用：落盘指令、乐观翻动播放态、发 Darwin 通知唤醒主程序。
    public func postCommand(_ action: MusicWidgetAction, notify: Bool = true) {
        guard let dir = containerURL else { return }
        let cmd = MusicWidgetCommand(action: action)
        if let data = try? encoder.encode(cmd) {
            try? data.write(to: dir.appendingPathComponent(MusicWidgetConstants.commandFilename), options: .atomic)
        }
        var snap = loadSnapshot()
        if snap.hasSong && snap.appRunning {
            let now = Date()
            let cur = snap.estimatedCurrentTime(at: now)
            switch action {
            case .toggle:
                snap.currentTime = cur
                snap.isPlaying.toggle()
                snap.updatedAt = now
                saveSnapshot(snap)
            case .play:
                snap.currentTime = cur
                snap.isPlaying = true
                snap.updatedAt = now
                saveSnapshot(snap)
            case .pause:
                snap.currentTime = cur
                snap.isPlaying = false
                snap.updatedAt = now
                saveSnapshot(snap)
            case .next, .previous:
                break
            }
        }
        if notify {
            let center = CFNotificationCenterGetDarwinNotifyCenter()
            let name = CFNotificationName(MusicWidgetConstants.commandNotificationName as CFString)
            CFNotificationCenterPostNotification(center, name, nil, nil, true)
        }
    }

    public func consumePendingCommand(maxAge: TimeInterval = 12) -> MusicWidgetCommand? {
        guard let dir = containerURL else { return nil }
        let url = dir.appendingPathComponent(MusicWidgetConstants.commandFilename)
        guard let data = try? Data(contentsOf: url),
              let cmd = try? decoder.decode(MusicWidgetCommand.self, from: data) else {
            return nil
        }
        try? FileManager.default.removeItem(at: url)
        guard Date().timeIntervalSince(cmd.createdAt) <= maxAge else { return nil }
        return cmd
    }
}
