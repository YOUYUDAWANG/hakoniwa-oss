#if DEBUG
import Foundation
import Observation

private let sampleTimeoutSeconds = 45

enum ProbeIssue: String, Codable {
    case missingSample, missingFollower, badDuration, noStart, seekFailed, noFinish, noAdvance, timeout, playbackError

    var label: String {
        switch self {
        case .missingSample: "未找到样本"
        case .missingFollower: "未找到下一首"
        case .badDuration: "时长不符或无法读取"
        case .noStart: "未起播"
        case .seekFailed: "未跳到指定位置"
        case .noFinish: "未自然播完"
        case .noAdvance: "下一首未起播"
        case .timeout: "超过 \(sampleTimeoutSeconds) 秒"
        case .playbackError: "播放出错"
        }
    }
}

struct ProbeResult: Codable, Identifiable {
    let id: Int
    let songID: String?
    let title: String?
    let format: String
    let profile: StreamProfile
    let variant: StreamVariant?
    let libraryDuration: Double?
    let playerDuration: Double?
    let startMS: Int?
    let seekMS: Int?
    let seekPosition: Double?
    let endPosition: Double?
    let nextSongID: String?
    let didAdvance: Bool
    let error: ProbeError?
    let issues: [ProbeIssue]

    var passed: Bool { issues.isEmpty }
}

struct ProbeSummary: Codable {
    enum State: String, Codable {
        case complete, cancelled, libraryError
    }

    let time: Date
    let state: State
    let results: [ProbeResult]
    let error: ProbeError?

    static let expectedCount = 12

    private static var url: URL { ProbeLog.documents.appending(component: "probe-summary.json") }

    static func load() -> Self? {
        guard let data = try? Data(contentsOf: url) else { return nil }
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        return try? decoder.decode(Self.self, from: data)
    }

    func save() throws {
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        try FileManager.default.createDirectory(at: ProbeLog.documents, withIntermediateDirectories: true)
        try encoder.encode(self).write(to: Self.url, options: .atomic)
    }
}

@MainActor
@Observable
final class PlaybackProbe {
    private let library: MusicLibrary
    private let player: MusicPlayer
    @ObservationIgnored private var task: Task<Void, Never>?

    private(set) var isRunning = false
    private(set) var currentLabel: String?
    private(set) var results: [ProbeResult] = []
    private(set) var summary = ProbeSummary.load()
    private(set) var writeFailed = false

    init(library: MusicLibrary, player: MusicPlayer) {
        self.library = library
        self.player = player
    }

    func start() {
        guard !isRunning, library.signedIn else { return }
        let saved = player.snapshot
        let wasPlaying = player.wantsPlayback
        let savedRepeat = player.repeatMode
        let savedRadioID = player.activeRadioStationID
        let savedRadioTitle = player.activeRadioTitle
        player.pause()
        player.repeatMode = .off
        player.beginTemporaryQueue()
        isRunning = true
        currentLabel = "正在挑选曲目"
        results = []
        summary = nil
        writeFailed = false
        task = Task { [weak self] in
            guard let self else { return }
            await run(saved: saved, wasPlaying: wasPlaying, savedRepeat: savedRepeat,
                      savedRadioID: savedRadioID, savedRadioTitle: savedRadioTitle)
        }
    }

    func cancel() { task?.cancel() }

    private func run(saved: QueueSnapshot, wasPlaying: Bool, savedRepeat: RepeatMode,
                     savedRadioID: String?, savedRadioTitle: String?) async {
        defer {
            player.repeatMode = savedRepeat
            player.restoreRadioMetadata(stationID: savedRadioID, title: savedRadioTitle)
            player.restoreQueue(saved, play: wasPlaying && library.signedIn)
            task = nil
            currentLabel = nil
            isRunning = false
        }
        let time = Date()
        var state = ProbeSummary.State.complete
        var failure: ProbeError?
        do {
            let samples = try await library.probeSamples()
            let followers = samples.values.flatMap { $0 }
            for format in Song.probeFormats {
                for slot in 0..<2 {
                    try Task.checkCancellation()
                    let song = samples[format].flatMap { $0.indices.contains(slot) ? $0[slot] : nil }
                    try await runSample(song, format: format, followers: followers, profile: player.network.profile)
                }
            }
            // FLAC is the lossless format in the sample set.
            let lossless = samples["flac"] ?? []
            for slot in 0..<2 {
                try Task.checkCancellation()
                let song = lossless.indices.contains(slot) ? lossless[slot] : nil
                try await runSample(song, format: "flac", followers: followers, profile: .saver)
            }
        } catch {
            if Task.isCancelled || error is CancellationError {
                state = .cancelled
            } else {
                state = .libraryError
                failure = ProbeError(error)
            }
        }
        let report = ProbeSummary(time: time, state: state, results: results, error: failure)
        summary = report
        do {
            try report.save()
        } catch {
            writeFailed = true
        }
    }

    private func runSample(_ song: Song?, format: String, followers: [Song], profile: StreamProfile) async throws {
        currentLabel = song?.title ?? format.uppercased()
        let result: ProbeResult
        if let song, let follower = followers.first(where: { $0.id != song.id && $0.format == "mp3" })
            ?? followers.first(where: { $0.id != song.id }) {
            result = try await measure(song, followedBy: follower, profile: profile)
        } else {
            result = ProbeResult(id: results.count, songID: song?.id, title: song?.title, format: format, profile: profile,
                                 variant: nil, libraryDuration: song?.duration, playerDuration: nil, startMS: nil,
                                 seekMS: nil, seekPosition: nil, endPosition: nil, nextSongID: nil, didAdvance: false, error: nil,
                                 issues: [song == nil ? .missingSample : .missingFollower])
        }
        results.append(result)
    }

    private func measure(_ song: Song, followedBy follower: Song, profile: StreamProfile) async throws -> ProbeResult {
        let deadline = ContinuousClock.now + .seconds(sampleTimeoutSeconds)
        player.replaceQueue([song, follower], at: 0, profile: profile)
        defer { player.pause() }

        try await wait(until: deadline) {
            player.current?.id == song.id && player.hasStarted && player.playerDuration != nil
        }
        let measured = player.playerDuration
        let variant = player.target?.variant
        let onset = player.startedMS
        let libraryDuration = song.knownDuration
        let seekTarget = measured.map { max(0, $0 - 8) }
        var issues: [ProbeIssue] = []
        if onset == nil { issues.append(.noStart) }
        if libraryDuration <= 0 || measured.map({ abs($0 - libraryDuration) > 2 }) != false {
            issues.append(.badDuration)
        }

        if onset != nil, let seekTarget, player.current?.id == song.id, player.failure == nil {
            player.seek(to: seekTarget)
            try await wait(until: deadline) {
                player.lastFinish?.songID == song.id && player.current?.id == follower.id && player.hasStarted
            }
        }

        let finished = player.lastFinish.flatMap { $0.songID == song.id ? $0 : nil }
        let seek = finished?.seek ?? (player.current?.id == song.id ? player.lastSeek : nil)
        let advanced = finished?.nextID == follower.id && player.current?.id == follower.id && player.hasStarted
        if let seekTarget, seek.map({ abs($0.position - seekTarget) > 1 }) != false { issues.append(.seekFailed) }
        if finished == nil || measured.map({ duration in
            finished.map { abs($0.position - duration) > 2 } ?? true
        }) == true { issues.append(.noFinish) }
        if !advanced { issues.append(.noAdvance) }
        if ContinuousClock.now >= deadline { issues.append(.timeout) }
        if player.failure != nil { issues.append(.playbackError) }

        return ProbeResult(id: results.count, songID: song.id, title: song.title, format: song.format, profile: profile,
                           variant: variant, libraryDuration: song.duration, playerDuration: measured, startMS: onset,
                           seekMS: seek?.milliseconds, seekPosition: seek?.position,
                           endPosition: finished?.position, nextSongID: finished?.nextID,
                           didAdvance: advanced, error: player.failure, issues: issues)
    }

    private func wait(until deadline: ContinuousClock.Instant, for condition: () -> Bool) async throws {
        while ContinuousClock.now < deadline && player.failure == nil && !condition() {
            try await Task.sleep(for: .milliseconds(100))
        }
        try Task.checkCancellation()
    }
}

extension MusicLibrary {
    func probeSamples() async throws -> [String: [Song]] {
        let requested = Set(Song.probeFormats)
        let seed = Int.random(in: 1...Int(Int32.max))
        var offset = 0
        var samples: [String: [Song]] = [:]
        var seen: Set<String> = []
        for _ in 0..<30 {
            try Task.checkCancellation()
            let page = try await songs(offset: offset, seed: seed)
            for song in page.songs where requested.contains(song.format) && seen.insert(song.id).inserted {
                if samples[song.format, default: []].count < 2 {
                    samples[song.format, default: []].append(song)
                }
            }
            if requested.allSatisfy({ samples[$0]?.count == 2 }) { break }
            if let next = page.next, next > offset {
                offset = next
            } else if offset != 0 || page.total.map({ $0 <= page.songs.count }) == true {
                break
            }
            // The Subsonic fallback returns a fresh random batch with no next cursor.
        }
        return samples
    }
}
#endif
