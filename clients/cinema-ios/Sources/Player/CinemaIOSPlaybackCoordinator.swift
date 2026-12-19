import AVFoundation
import Foundation
import Libmpv
import MediaPlayer
import Observation
import SDWebImage
import UIKit

struct CinemaIOSMPVTrack: Identifiable {
    let id: String
    let label: String
    let lang: String
    let selected: Bool
    let external: Bool
}

struct CinemaIOSRemoteSubItem: Identifiable {
    let id: String
    let name: String
    let provider: String
    let format: String
    let lang: String
    let matchNote: String
}

/// iOS 原生播放器协调器（对标 macOS `CinemaPlayerWindowController` 的串行进度、外挂字幕、弹幕、防竞态与锁屏控制不变量）。
@MainActor
@Observable
final class CinemaIOSPlaybackCoordinator {
    private unowned let store: CinemaStore

    var isPresenting = false
    var currentInfo: CinemaPlayInfo?
    var displayTitle = ""
    var seriesName = ""

    var position: Double = 0
    var duration: Double = 0
    var bufferedFraction: Double = 0
    var isPaused = false
    var isBuffering = true
    var bufferStatusText = "连接片源…"
    var liveTelemetryLine = ""
    var detailedStatsText = ""
    var showStatsOverlay = false
    var speed: Double = 1.0
    var aspectFill = false
    var anime4k: Anime4KPreset = .off
    var ended = false

    var audioTracks: [CinemaIOSMPVTrack] = []
    var subTracks: [CinemaIOSMPVTrack] = []
    var activeAudioID = "no"
    var activeSubID = "no"
    var secondarySubID = "no"
    var subDelay: Double = 0
    var subScale: Double = 1.0

    var chapters: [(title: String, time: Double)] = []
    var showSkipIntro = false
    var introStart: Double = 0
    var introEnd: Double?
    var outroStart: Double?
    var showEDSkip = false
    var nextUpCountdown: Int?
    var nextUpLabel = ""
    var errorMessage: String?
    var switchFailedMessage: String?
    var hudText: String?
    var hudSymbol: String?

    var danmakuEnabled = false
    var danmakuCount = 0
    var danmakuMatchedTitle = ""
    var danmakuLoading = false
    var danmakuError = ""
    var danmakuCandidates: [CinemaDanmakuCandidate] = []
    var danmakuOffset: Double = 0
    var danmakuOpacity: Double = 0.82
    var danmakuArea: Double = 0.50

    var subSearching = false
    var subDownloading = false
    var subSearchItems: [CinemaIOSRemoteSubItem] = []
    var subSearchError = ""

    @ObservationIgnored let videoView = MPVMetalVideoView(frame: .zero)
    @ObservationIgnored let danmakuView = CinemaDanmakuView(frame: .zero)
    @ObservationIgnored let deviceControls = CinemaIOSDeviceControls()

    @ObservationIgnored private var core: MPVCore?
    @ObservationIgnored private var sessionSeq = 0
    @ObservationIgnored private var subSearchSeq = 0
    @ObservationIgnored private var danmakuSeq = 0
    @ObservationIgnored private var fileLoaded = false
    @ObservationIgnored private var movableText = false
    @ObservationIgnored private var lastSubPosition = 100
    @ObservationIgnored private var retryBudget = CinemaStreamRetryBudget()
    @ObservationIgnored private var watchID = ""
    @ObservationIgnored private var watchedSeconds: Double = 0
    @ObservationIgnored private var lastPos: Double = 0
    @ObservationIgnored private var lastSavedPos: Double = 0
    @ObservationIgnored private var savedFinishedForWatch = ""
    @ObservationIgnored private var subDir: URL?
    @ObservationIgnored private var extraSubCounter = 100
    @ObservationIgnored private var preferredVersionLabelBySeries: [String: String] = [:]
    @ObservationIgnored private var pendingSwitchRetry: (itemID: String, sourceID: String, startOverride: Double?)?
    @ObservationIgnored private var progressTail: Task<Void, Never>?
    @ObservationIgnored private var telemetryTimer: Timer?
    @ObservationIgnored private var offsetTail: Task<Void, Never>?
    @ObservationIgnored private var subDelaySyncTask: Task<Void, Never>?
    @ObservationIgnored private var pendingSubDelaySync: (seriesID: String, itemID: String, offset: Double)?
    @ObservationIgnored private var hudTask: Task<Void, Never>?
    @ObservationIgnored private var nextUpTimer: Timer?
    @ObservationIgnored private var outroDismissed = false
    @ObservationIgnored private var edSkipShown = false
    @ObservationIgnored private var videoDisabledForInactive = false
    @ObservationIgnored private var nowPlayingArtwork: MPMediaItemArtwork?
    @ObservationIgnored private var artworkLoadedURL: String?
    @ObservationIgnored private var mediaCommandTokens: [(MPRemoteCommand, Any)] = []
    @ObservationIgnored private var interruptionObserver: NSObjectProtocol?
    @ObservationIgnored private var routeChangeObserver: NSObjectProtocol?
    @ObservationIgnored private var resignActiveObserver: NSObjectProtocol?
    @ObservationIgnored private var activeObserver: NSObjectProtocol?
    @ObservationIgnored private var backgroundObserver: NSObjectProtocol?
    @ObservationIgnored private var foregroundObserver: NSObjectProtocol?
    @ObservationIgnored var onWillResignActive: (() -> Void)?

    private static let saveInterval: Double = 15.0
    static let doneShareThreshold: Double = 0.92

    init(store: CinemaStore) {
        self.store = store
        self.speed = max(0.5, min(3.0, UserDefaults.standard.object(forKey: "cinema.ios.speed") as? Double ?? 1.0))
        self.subScale = max(0.6, min(1.8, UserDefaults.standard.object(forKey: "cinema.ios.subScale") as? Double ?? 1.0))
        let savedOp = UserDefaults.standard.object(forKey: "cinema.ios.dmOpacity") as? Double ?? 0.82
        let savedArea = UserDefaults.standard.object(forKey: "cinema.ios.dmArea") as? Double ?? 0.50
        self.danmakuOpacity = max(0.3, min(1.0, savedOp))
        self.danmakuArea = max(0.25, min(0.85, savedArea))
        self.danmakuView.opacityLevel = CGFloat(self.danmakuOpacity)
        self.danmakuView.areaRatio = CGFloat(self.danmakuArea)
    }

    func setDanmakuOpacity(_ value: Double) {
        let clamped = max(0.3, min(1.0, value))
        danmakuOpacity = clamped
        danmakuView.opacityLevel = CGFloat(clamped)
        UserDefaults.standard.set(clamped, forKey: "cinema.ios.dmOpacity")
    }

    func setDanmakuArea(_ value: Double) {
        let clamped = max(0.25, min(0.85, value))
        danmakuArea = clamped
        danmakuView.areaRatio = CGFloat(clamped)
        UserDefaults.standard.set(clamped, forKey: "cinema.ios.dmArea")
    }

    var isOpen: Bool { isPresenting }

    static func isCompleted(seconds: Double, duration: Double) -> Bool {
        CinemaPlaybackPolicy.isCompleted(seconds: seconds, duration: duration)
    }

    static func introRange(markingEndAt seconds: Double) -> (start: Double, end: Double)? {
        guard seconds.isFinite, seconds >= 10, seconds <= 600 else { return nil }
        return (max(0, seconds - 90), seconds)
    }

    func preferredVersionLabel(forSeries seriesID: String) -> String? {
        preferredVersionLabelBySeries[seriesID]
    }

    func bringToFront() {
        if currentInfo != nil {
            isPresenting = true
        }
    }

    func notifySwitchFailed(message: String, itemID: String, sourceID: String, startOverride: Double?) {
        guard isPresenting else {
            store.showToast(message, isError: true)
            return
        }
        pendingSwitchRetry = (itemID, sourceID, startOverride)
        switchFailedMessage = message
        isBuffering = false
    }

    func cancelPendingProgressAndReset() {
        subDelaySyncTask?.cancel()
        subDelaySyncTask = nil
        pendingSubDelaySync = nil
        offsetTail?.cancel()
        offsetTail = nil
        progressTail?.cancel()
        progressTail = nil
        savedFinishedForWatch = ""
        preferredVersionLabelBySeries = [:]
    }

    func startPlayback(info: CinemaPlayInfo) {
        guard let url = info.external, !url.isEmpty else { return }
        flushSubDelaySync()
        sessionSeq += 1
        let sid = sessionSeq
        pendingSwitchRetry = nil
        switchFailedMessage = nil
        errorMessage = nil
        retryBudget.beginSession(itemID: info.id)
        currentInfo = info
        fileLoaded = false
        ended = false
        outroDismissed = false
        edSkipShown = false
        showEDSkip = false
        videoDisabledForInactive = false
        nextUpTimer?.invalidate()
        nextUpCountdown = nil

        let startAt: Double
        if info.start > 0, let dur = info.duration, dur > 30, info.start >= dur - 30 {
            startAt = 0
        } else {
            startAt = max(0, info.start)
        }
        watchID = UUID().uuidString
        watchedSeconds = 0
        position = startAt
        lastPos = startAt
        lastSavedPos = startAt
        duration = info.duration ?? 0
        bufferedFraction = 0
        isPaused = false
        isBuffering = true
        bufferStatusText = "连接片源…"
        savedFinishedForWatch = ""

        displayTitle = {
            if info.type == "Episode", !info.seriesName.isEmpty {
                var parts: [String] = []
                if let s = info.season, let e = info.episode {
                    parts.append(String(format: "S%02dE%02d", s, e))
                } else if let e = info.episode {
                    parts.append("第 \(e) 集")
                }
                if !info.name.isEmpty { parts.append(info.name) }
                return parts.isEmpty ? info.label : parts.joined(separator: " · ")
            }
            return info.label.isEmpty ? info.name : info.label
        }()
        seriesName = info.seriesName
        chapters = info.chapters.map { ($0.name, $0.start) }
        introStart = info.intro?.start ?? 0
        introEnd = info.intro?.end
        outroStart = info.intro?.outro
        nextUpLabel = info.next?.label ?? ""

        store.nowPlayingTitle = seriesName.isEmpty ? displayTitle : "\(seriesName) · \(displayTitle)"
        store.nowPlayingPaused = false

        CinemaWarmup.shared.startForeground(url, resume: startAt)
        configureAudioSession()
        installInterruptionObserver()
        setupRemoteCommands()
        deviceControls.beginSession()
        UIApplication.shared.isIdleTimerDisabled = true
        CinemaOrientationController.shared.allowPlaybackRotation(preferLandscape: true)

        let mpv = ensureCore()
        danmakuView.clearAllData()
        danmakuView.setBuffering(false)
        danmakuCandidates = []
        danmakuMatchedTitle = ""
        danmakuError = ""
        danmakuCount = 0
        subSearchItems = []
        subSearchError = ""
        subSearching = false
        subDownloading = false

        let localAnime4K = info.seriesId.isEmpty
            ? nil
            : UserDefaults.standard.string(forKey: "cinema.ios.series.\(info.seriesId).anime4k")
        let resolvedAnime4K = CinemaPlaybackPolicy.resolvedAnime4KPreset(
            seriesPrefRaw: info.seriesPrefs?.anime4k,
            localSeriesFallback: localAnime4K
        )
        anime4k = resolvedAnime4K
        mpv.applyAnime4K(resolvedAnime4K)

        if let sp = info.seriesPrefs {
            danmakuOffset = sp.dmOffset ?? 0
            danmakuView.timeOffset = danmakuOffset
            let dmOn = sp.dmOn ?? UserDefaults.standard.bool(forKey: "cinema.ios.dmDefaultOn")
            danmakuEnabled = dmOn
            danmakuView.enabled = dmOn
            let restoredDelay = sp.epSubOffsets?[info.id]
                ?? (UserDefaults.standard.object(forKey: "cinema.ios.subDelay.\(info.id)") as? Double)
                ?? 0
            subDelay = restoredDelay
            if dmOn { requestDanmakuLoad(query: nil, sourceKey: nil) }
        } else {
            danmakuOffset = 0
            danmakuView.timeOffset = 0
            let dmOn = UserDefaults.standard.bool(forKey: "cinema.ios.dmDefaultOn")
            danmakuEnabled = dmOn
            danmakuView.enabled = dmOn
            subDelay = (UserDefaults.standard.object(forKey: "cinema.ios.subDelay.\(info.id)") as? Double) ?? 0
            if dmOn { requestDanmakuLoad(query: nil, sourceKey: nil) }
        }

        subDir.map { try? FileManager.default.removeItem(at: $0) }
        subDir = FileManager.default.temporaryDirectory.appendingPathComponent("hakoniwa-ios-subs-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: subDir!, withIntermediateDirectories: true)

        mpv.set("speed", String(format: "%.2f", speed))
        danmakuView.setPlaybackSpeed(speed)
        mpv.set("sub-scale", String(format: "%.2f", subScale))
        mpv.set("sub-delay", String(format: "%.2f", subDelay))
        mpv.set("panscan", aspectFill ? "1" : "0")
        mpv.set("vid", "auto")
        mpv.set("alang", CinemaPlaybackPolicy.mpvAudioLangPriority(for: info.originalLanguage))
        mpv.set("aid", "auto")
        mpv.set("start", startAt > 1 ? "+\(Int(startAt))" : "none")
        mpv.set("pause", "no")
        if let headers = store.client?.mpvAuthHeaderFields(for: url) {
            mpv.set("http-header-fields", headers)
            mpv.command(["loadfile", url, "replace"])
        } else {
            mpv.set("http-header-fields", "")
            mpv.command(["loadfile", mpv.stream.path(url), "replace"])
        }

        if startAt > 1 {
            showHUD("续播 \(cinemaFmtTime(startAt))", symbol: "play.fill")
        }
        isPresenting = true
        startTelemetryTimer()
        loadNowPlayingArtwork(for: info, sessionID: sid)
        updateNowPlaying()

        let extSubs = info.subtitles.filter(\.external)
        if !extSubs.isEmpty {
            Task { [weak self] in
                await self?.loadExternalSubtitles(subs: extSubs, itemID: info.id, sourceID: info.source, sessionID: sid)
            }
        }
    }

    func closeIfOpen() {
        guard isPresenting || core != nil else { return }
        sessionSeq += 1
        danmakuSeq += 1
        subSearchSeq += 1
        flushSubDelaySync()
        enqueueSaveProgress(finished: ended, refreshStoreAfter: true, force: true)
        nextUpTimer?.invalidate()
        nextUpTimer = nil
        telemetryTimer?.invalidate()
        telemetryTimer = nil
        liveTelemetryLine = ""
        detailedStatsText = ""
        showStatsOverlay = false
        nextUpCountdown = nil
        showEDSkip = false
        hudTask?.cancel()
        retryBudget.reset()
        videoDisabledForInactive = false
        CinemaWarmup.shared.cancel()
        teardownRemoteCommands()
        removeInterruptionObserver()
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        deviceControls.endSession()
        UIApplication.shared.isIdleTimerDisabled = false
        CinemaOrientationController.shared.lockPortrait()
        danmakuView.clearAllData()

        if let mpv = core {
            mpv.set("mute", "yes")
            mpv.set("pause", "yes")
            mpv.set("vid", "no")
            mpv.destroyAsync()
            core = nil
        }
        subDir.map { try? FileManager.default.removeItem(at: $0) }
        subDir = nil
        nowPlayingArtwork = nil
        artworkLoadedURL = nil
        isPresenting = false
        currentInfo = nil
        store.nowPlayingTitle = nil
        store.nowPlayingPaused = false
    }

    private func ensureCore() -> MPVCore {
        if let core { return core }
        let mpv = MPVCore(metalLayer: videoView.metalLayer)
        // iOS 内存保守调优：限制解复用缓存，防止 4K 原盘切后台触发 Jetsam OOM
        mpv.set("demuxer-max-bytes", "40MiB")
        mpv.set("demuxer-max-back-bytes", "12MiB")
        mpv.onEvent = { [weak self] _, ev in
            self?.handleMPVEvent(ev)
        }
        videoView.onDrawableSizeChanged = { [weak mpv] _ in
            mpv?.requestSurfaceResizeWakeup()
        }
        core = mpv
        return mpv
    }

    // MARK: - 播放控制

    func togglePause() {
        core?.commandAsync(["cycle", "pause"])
        showHUD(isPaused ? "继续播放" : "已暂停", symbol: isPaused ? "play.fill" : "pause.fill")
    }

    func setPaused(_ want: Bool) {
        core?.setAsync("pause", want ? "yes" : "no")
    }

    func seekAbsolute(_ seconds: Double, exact: Bool = true) {
        guard let mpv = core, duration > 0 else { return }
        let t = max(0, min(duration - 0.2, seconds))
        let buffered = max(position, mpv.double("demuxer-cache-time") ?? position)
        mpv.stream.current?.expectDistantSeek(t > buffered + 5)
        mpv.commandAsync(["seek", String(t), exact ? "absolute+exact" : "absolute"])
        position = t
        lastPos = t
        if t < duration - 2 {
            ended = false
            nextUpTimer?.invalidate()
            nextUpCountdown = nil
        }
        if let outro = outroStart, t < outro - 3 {
            edSkipShown = false
            showEDSkip = false
        }
        updateNowPlaying()
    }

    func jump(_ delta: Double) {
        guard let mpv = core else { return }
        let buffered = max(position, mpv.double("demuxer-cache-time") ?? position)
        mpv.stream.current?.expectDistantSeek(position + delta > buffered + 5)
        mpv.commandAsync(["seek", String(delta), "relative"])
        if delta < 0 { ended = false }
        showHUD(delta > 0 ? "+\(Int(delta))s" : "\(Int(delta))s", symbol: delta > 0 ? "goforward" : "gobackward")
    }

    func setSpeed(_ rate: Double, persist: Bool = true) {
        let r = max(0.25, min(3.0, (rate * 100).rounded() / 100))
        speed = r
        core?.setAsync("speed", String(format: "%.2f", r))
        danmakuView.setPlaybackSpeed(r)
        if persist {
            UserDefaults.standard.set(r, forKey: "cinema.ios.speed")
            showHUD(String(format: "倍速 %.2g×", r), symbol: "gauge.with.needle")
        }
        updateNowPlaying()
    }

    func setTemporaryHoldSpeed(_ boost: Double?) {
        if let boost {
            core?.setAsync("speed", String(format: "%.2f", boost))
            danmakuView.setPlaybackSpeed(boost)
        } else {
            core?.setAsync("speed", String(format: "%.2f", speed))
            danmakuView.setPlaybackSpeed(speed)
        }
    }

    func toggleAspectFill() {
        aspectFill.toggle()
        core?.setAsync("panscan", aspectFill ? "1" : "0")
        showHUD(aspectFill ? "铺满屏幕" : "原始比例", symbol: "aspectratio")
    }

    func setAnime4K(_ preset: Anime4KPreset) {
        anime4k = preset
        core?.applyAnime4K(preset)
        if let sid = currentInfo?.seriesId, !sid.isEmpty {
            UserDefaults.standard.set(preset.rawValue, forKey: "cinema.ios.series.\(sid).anime4k")
        }
        pushSeriesPref(["anime4k": preset.rawValue])
        showHUD("Anime4K：\(preset.shortLabel)", symbol: "sparkles")
    }

    func selectAudioTrack(_ id: String) {
        core?.set("aid", id)
        activeAudioID = id
        refreshTracks()
        if let hit = audioTracks.first(where: { $0.id == id }) {
            let tok = !hit.lang.isEmpty ? hit.lang : hit.label
            saveLocalAndRemotePref("audio_lang", value: tok)
        }
    }

    func selectSubTrack(_ id: String, secondary: Bool = false) {
        if secondary {
            core?.set("secondary-sid", id)
            secondarySubID = id
            let tok = id == "no" ? "no" : (subTracks.first(where: { $0.id == id }).map { !$0.lang.isEmpty ? $0.lang : $0.label } ?? id)
            saveLocalAndRemotePref("sec_sub_lang", value: tok)
        } else {
            core?.set("sid", id)
            activeSubID = id
            let tok = id == "no" ? "no" : (subTracks.first(where: { $0.id == id }).map { !$0.lang.isEmpty ? $0.lang : $0.label } ?? id)
            saveLocalAndRemotePref("sub_lang", value: tok)
            if id != "no" && secondarySubID == id {
                core?.set("secondary-sid", "no")
                secondarySubID = "no"
                saveLocalAndRemotePref("sec_sub_lang", value: "no")
            }
        }
        updateMovableTextFlag()
        refreshTracks()
    }

    func adjustSubDelay(_ delta: Double?) {
        let next = delta == nil ? 0 : round((subDelay + delta!) * 100) / 100
        subDelay = next
        core?.setAsync("sub-delay", String(format: "%.2f", next))
        if let info = currentInfo {
            let localKey = "cinema.ios.subDelay.\(info.id)"
            if abs(next) < 0.01 {
                UserDefaults.standard.removeObject(forKey: localKey)
            } else {
                UserDefaults.standard.set(next, forKey: localKey)
            }
            if !info.seriesId.isEmpty {
                scheduleSubDelaySync(seriesID: info.seriesId, itemID: info.id, offset: next)
            }
        }
        showHUD(abs(next) < 0.01 ? "字幕偏移归零" : String(format: "字幕偏移 %+.1fs", next), symbol: "clock.arrow.2.circlepath")
    }

    func setSubScale(_ s: Double) {
        subScale = max(0.6, min(1.8, (s * 100).rounded() / 100))
        core?.setAsync("sub-scale", String(format: "%.2f", subScale))
        UserDefaults.standard.set(subScale, forKey: "cinema.ios.subScale")
    }

    func updateSubtitleClearance(controlsVisible: Bool, containerHeight: CGFloat) {
        guard containerHeight > 0 else { return }
        let target: Int = (controlsVisible && movableText) ? max(65, 100 - Int(ceil(106 * 100 / containerHeight))) : 100
        if lastSubPosition != target {
            core?.setAsync("sub-pos", String(target))
            lastSubPosition = target
        }
    }

    func toggleDanmaku() {
        danmakuEnabled.toggle()
        danmakuView.enabled = danmakuEnabled
        UserDefaults.standard.set(danmakuEnabled, forKey: "cinema.ios.dmDefaultOn")
        pushSeriesPref(["dm_on": danmakuEnabled])
        if danmakuEnabled && danmakuCount == 0 {
            requestDanmakuLoad(query: nil, sourceKey: nil)
        }
        showHUD(danmakuEnabled ? "弹幕已开" : "弹幕已关", symbol: "text.bubble")
    }

    func adjustDanmakuOffset(_ delta: Double?) {
        danmakuOffset = delta == nil ? 0 : round((danmakuOffset + delta!) * 10) / 10
        danmakuView.timeOffset = danmakuOffset
        pushSeriesPref(["dm_offset": danmakuOffset])
    }

    func skipIntro() {
        guard let end = introEnd, end > position + 2 else { return }
        seekAbsolute(end, exact: false)
        showSkipIntro = false
        showHUD("已跳过片头", symbol: "forward.frame.fill")
    }

    func saveCurrentPosAsIntroEnd() {
        guard let sid = currentInfo?.seriesId, !sid.isEmpty,
              let range = Self.introRange(markingEndAt: position) else {
            showHUD("请在正片前 10 分钟内标记片头终点", symbol: "info.circle", seconds: 2.0)
            return
        }
        introStart = range.start
        introEnd = range.end
        let epoch = store.authEpoch
        Task { [weak self] in
            guard let self, self.store.authEpoch == epoch, let client = self.store.client else { return }
            do {
                try await client.postVoid("api/cinema/intro/\(self.esc(sid))", json: ["start": range.start, "end": range.end])
            } catch {
                self.store.showToast("片头标记保存失败：\(error.localizedDescription)", isError: true)
            }
        }
        showHUD("已记住本剧片头终点 \(cinemaFmtTime(range.end))", symbol: "checkmark.circle.fill", seconds: 1.8)
    }

    func switchVersion(sourceID: String) {
        guard let info = currentInfo, !sourceID.isEmpty, sourceID != info.source else { return }
        if !info.seriesId.isEmpty,
           let matched = info.versions.first(where: { $0.id == sourceID }),
           !matched.label.isEmpty {
            preferredVersionLabelBySeries[info.seriesId] = matched.label
        }
        let resume = position > 2 ? position : info.start
        enqueueSaveProgress(finished: false)
        isBuffering = true
        bufferStatusText = "切换片源…"
        Task {
            await store.playItem(id: info.id, sourceID: sourceID, startOverride: resume, fromPlayerSwitch: true)
        }
    }

    func playEpisode(id: String) {
        guard let info = currentInfo, id != info.id else { return }
        enqueueSaveProgress(finished: false)
        let pref = info.seriesId.isEmpty ? nil : preferredVersionLabelBySeries[info.seriesId]
        Task { await store.playItem(id: id, preferredVersionLabel: pref, fromPlayerSwitch: true) }
    }

    func playNext() {
        guard let nextID = currentInfo?.next?.id else { return }
        showEDSkip = false
        playEpisode(id: nextID)
    }

    func playPrev() {
        guard let prevID = currentInfo?.prev?.id else { return }
        showEDSkip = false
        playEpisode(id: prevID)
    }

    func cancelNextUp() {
        outroDismissed = true
        showEDSkip = false
        nextUpTimer?.invalidate()
        nextUpCountdown = nil
    }

    func retryCurrentStream() {
        guard let info = currentInfo else { return }
        errorMessage = nil
        switchFailedMessage = nil
        isBuffering = true
        bufferStatusText = "重连中…"
        let resume = position > 2 ? position : info.start
        Task { await store.playItem(id: info.id, sourceID: info.source, startOverride: resume, fromPlayerSwitch: true) }
    }

    func retryPendingSwitch() {
        guard let pending = pendingSwitchRetry else { return }
        switchFailedMessage = nil
        Task {
            await store.playItem(
                id: pending.itemID,
                sourceID: pending.sourceID,
                startOverride: pending.startOverride,
                fromPlayerSwitch: true
            )
        }
    }

    func openAskNijikaCurrentLine() {
        guard let info = currentInfo else { return }
        setPaused(true)
        let line = core?.string("sub-text") ?? ""
        let ts = cinemaFmtTime(position)
        let prefill = line.isEmpty
            ? "我在看《\(displayTitle)》（\(ts)），想和你聊聊这一段："
            : "我在看《\(displayTitle)》（\(ts)），刚看到这句台词：\n「\(line)」\n"
        store.openAskNijika(itemID: info.id, title: displayTitle, subtitle: "看到 \(ts)", summary: line, prefill: prefill)
    }

    func showHUD(_ text: String, symbol: String, seconds: Double = 1.3) {
        hudText = text
        hudSymbol = symbol
        hudTask?.cancel()
        hudTask = Task {
            try? await Task.sleep(for: .seconds(seconds))
            if !Task.isCancelled {
                hudText = nil
                hudSymbol = nil
            }
        }
    }

    // MARK: - mpv 事件

    private func handleMPVEvent(_ ev: UnsafePointer<mpv_event>) {
        switch ev.pointee.event_id {
        case MPV_EVENT_SEEK:
            core?.stream.current?.seekStarted()
        case MPV_EVENT_FILE_LOADED:
            fileLoaded = true
            isBuffering = false
            bufferStatusText = ""
            errorMessage = nil
            danmakuView.setBuffering(false)
            syncChapters()
            applySeriesTrackPrefs()
            refreshTracks()
            updateMovableTextFlag()
            updateNowPlaying()
        case MPV_EVENT_END_FILE:
            let data = ev.pointee.data?.assumingMemoryBound(to: mpv_event_end_file.self).pointee
            if data?.reason == MPV_END_FILE_REASON_ERROR {
                let errText = String(cString: mpv_error_string(data?.error ?? 0))
                handleStreamFailure(detail: errText)
            }
        case MPV_EVENT_PROPERTY_CHANGE:
            let p = ev.pointee.data.assumingMemoryBound(to: mpv_event_property.self).pointee
            let name = String(cString: p.name)
            switch name {
            case "time-pos":
                if p.format == MPV_FORMAT_DOUBLE {
                    let t = p.data.load(as: Double.self)
                    let dt = t - lastPos
                    if !isPaused && dt > 0 && dt < 3 {
                        watchedSeconds += dt
                        retryBudget.markPlaybackProgress(deltaSeconds: dt)
                    }
                    lastPos = t
                    position = t
                    danmakuView.tick(time: t, speed: speed)
                    checkIntroOutro(at: t)
                    if !isPaused && abs(t - lastSavedPos) >= Self.saveInterval {
                        enqueueSaveProgress(finished: false)
                    }
                    let remaining = duration - t
                    if !isPaused, remaining > 0, remaining <= 45, let nextID = currentInfo?.next?.id, let client = store.client {
                        CinemaWarmup.shared.prepare(nextID, client: client)
                    }
                }
            case "duration":
                if p.format == MPV_FORMAT_DOUBLE {
                    duration = p.data.load(as: Double.self)
                    updateNowPlaying()
                }
            case "pause":
                if p.format == MPV_FORMAT_FLAG {
                    let wasPaused = isPaused
                    isPaused = p.data.load(as: Int32.self) != 0
                    store.nowPlayingPaused = isPaused
                    danmakuView.setPaused(isPaused)
                    UIApplication.shared.isIdleTimerDisabled = !isPaused
                    updateNowPlaying()
                    if isPaused && !wasPaused { enqueueSaveProgress(finished: false) }
                }
            case "paused-for-cache":
                if p.format == MPV_FORMAT_FLAG {
                    let waiting = p.data.load(as: Int32.self) != 0
                    guard fileLoaded || waiting else { break }
                    isBuffering = waiting
                    danmakuView.setBuffering(waiting)
                    if waiting && bufferStatusText.isEmpty { bufferStatusText = "缓冲中…" }
                    if !waiting { bufferStatusText = "" }
                }
            case "cache-speed":
                if p.format == MPV_FORMAT_INT64, isBuffering {
                    let mpvBps = Double(p.data.load(as: Int64.self))
                    let readerBps = core?.stream.current?.currentDownloadBytesPerSecond ?? 0
                    let bps = Int64(max(mpvBps, readerBps))
                    if bps >= 1024 * 1024 {
                        bufferStatusText = String(format: "%.1f MB/s", Double(bps) / (1024 * 1024))
                    } else if bps >= 1024 {
                        bufferStatusText = "\(bps / 1024) KB/s"
                    }
                }
            case "demuxer-cache-time":
                if p.format == MPV_FORMAT_DOUBLE, duration > 0 {
                    bufferedFraction = min(1, p.data.load(as: Double.self) / duration)
                }
            case "sid":
                updateMovableTextFlag()
                refreshTracks()
            case "eof-reached":
                if p.format == MPV_FORMAT_FLAG, p.data.load(as: Int32.self) != 0, !ended {
                    let streamFailed = core?.stream.current?.didFail == true
                    let decision = CinemaPlaybackPolicy.decideEOF(
                        streamFailed: streamFailed,
                        canFallbackDirect: !retryBudget.usedDirectFallback && core?.stream.current != nil,
                        canRenewFreshStream: !retryBudget.usedFreshRenewal && currentInfo != nil
                    )
                    switch decision {
                    case .fallbackDirect, .renewFreshStream, .showStreamError:
                        // 断流引发的假 EOF 绝不能判成完播、抹掉断点或触发自动切下集
                        handleStreamFailure(detail: "网络连接中断")
                    case .markCompleted:
                        ended = true
                        enqueueSaveProgress(finished: true, force: true)
                        if currentInfo?.next != nil, !outroDismissed {
                            startNextUpCountdown(seconds: 6)
                        }
                    }
                }
            default:
                break
            }
        default:
            break
        }
    }

    private func handleStreamFailure(detail: String) {
        let decision = CinemaPlaybackPolicy.decideEndFileError(
            canFallbackDirect: !retryBudget.usedDirectFallback && core?.stream.current != nil && currentInfo?.external != nil,
            canRenewFreshStream: !retryBudget.usedFreshRenewal && currentInfo != nil
        )
        switch decision {
        case .fallbackDirect:
            guard retryBudget.consumeDirectFallback(), let mpv = core, let info = currentInfo, let url = info.external else { return }
            let resume = position > 2 ? position : info.start
            isBuffering = true
            bufferStatusText = "正在切换直连重连…"
            mpv.set("start", resume > 0 ? String(format: "%.2f", resume) : "none")
            if let headers = store.client?.mpvAuthHeaderFields(for: url) {
                mpv.set("http-header-fields", headers)
                mpv.command(["loadfile", url, "replace"])
            } else {
                mpv.command(["loadfile", mpv.stream.path(url, direct: true), "replace"])
            }
        case .renewFreshStream:
            guard retryBudget.consumeFreshRenewal(), let info = currentInfo else { return }
            let resume = position > 2 ? position : info.start
            isBuffering = true
            bufferStatusText = "正在续期重连…"
            showHUD("播放链接已续期，正在重连…", symbol: "arrow.triangle.2.circlepath")
            Task { [weak self] in
                guard let self else { return }
                await self.store.playItem(
                    id: info.id,
                    sourceID: info.source,
                    startOverride: resume,
                    fromPlayerSwitch: true
                )
            }
        case .showStreamError, .markCompleted:
            isBuffering = false
            danmakuView.setBuffering(true)
            enqueueSaveProgress(finished: false, force: true)
            errorMessage = "当前片源暂时无法播放（\(detail)）"
        }
    }

    private func syncChapters() {
        let mpvCh = core?.chapters() ?? []
        if !mpvCh.isEmpty {
            chapters = mpvCh.map { ($0.title, $0.time) }
        }
        if duration > 300, chapters.count >= 2,
           let det = CinemaChapterOpEdDetector.detect(chapters: chapters, duration: duration) {
            if introEnd == nil, let end = det.end {
                introStart = det.start
                introEnd = end
            }
            if outroStart == nil, let out = det.outro {
                outroStart = out
            }
        }
    }

    private func refreshTracks() {
        guard let mpv = core else { return }
        audioTracks = mpv.tracks("audio").map {
            CinemaIOSMPVTrack(id: $0.id, label: $0.label, lang: $0.lang, selected: $0.selected, external: $0.external)
        }
        subTracks = mpv.tracks("sub").map {
            CinemaIOSMPVTrack(id: $0.id, label: $0.label, lang: $0.lang, selected: $0.selected, external: $0.external)
        }
        activeAudioID = mpv.string("aid") ?? "no"
        activeSubID = mpv.string("sid") ?? "no"
        secondarySubID = mpv.string("secondary-sid") ?? "no"
    }

    private func updateMovableTextFlag() {
        let codec = core?.string("current-tracks/sub/codec") ?? ""
        movableText = ["subrip", "srt", "webvtt", "mov_text", "text"].contains(codec)
    }

    private func checkIntroOutro(at t: Double) {
        if let end = introEnd, end > 15 {
            showSkipIntro = t >= max(0, introStart - 1) && t < end - 2
        } else {
            showSkipIntro = false
        }
        if nextUpCountdown == nil, !outroDismissed, !isPaused, currentInfo?.next != nil, duration > 120 {
            let trigger = max(duration - 16, (outroStart ?? duration) + 75)
            if t >= min(duration - 10, trigger) {
                showEDSkip = false
                edSkipShown = true
                startNextUpCountdown(seconds: 8)
            } else if !edSkipShown, let ed = outroStart, ed > 60, ed < duration - 24, t >= ed {
                edSkipShown = true
                showEDSkip = true
            }
        }
    }

    private func startNextUpCountdown(seconds: Int) {
        guard nextUpCountdown == nil else { return }
        nextUpCountdown = seconds
        nextUpTimer?.invalidate()
        nextUpTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] t in
            Task { @MainActor [weak self] in
                guard let self else { t.invalidate(); return }
                guard let left = self.nextUpCountdown else { t.invalidate(); return }
                if left <= 1 {
                    t.invalidate()
                    self.nextUpCountdown = nil
                    self.playNext()
                } else {
                    self.nextUpCountdown = left - 1
                }
            }
        }
    }

    // MARK: - 串行进度 / 字幕 / 弹幕

    private func enqueueSaveProgress(
        finished: Bool,
        refreshStoreAfter: Bool = false,
        force: Bool = false,
        useBackgroundTask: Bool = false
    ) {
        guard let info = currentInfo else { return }
        let sec = max(0, lastPos)
        let dur = duration
        let isDone = finished || Self.isCompleted(seconds: sec, duration: dur)
        let curWatch = watchID
        let epoch = store.authEpoch
        let itemID = info.id
        let server = store.serverURL

        if !force && isDone && savedFinishedForWatch == curWatch {
            if refreshStoreAfter {
                let prev = progressTail
                progressTail = Task { @MainActor [weak self] in
                    await prev?.value
                    guard let self, !Task.isCancelled, self.store.authEpoch == epoch else { return }
                    await self.store.refreshAfterPlayback(itemID: itemID)
                }
            }
            return
        }

        lastSavedPos = sec
        let entry = CinemaPendingProgressEntry(
            server: server,
            itemID: itemID,
            seconds: sec,
            watched: watchedSeconds,
            finished: isDone,
            watchID: (watchedSeconds >= 30 || isDone) ? curWatch : nil,
            updatedAt: Date()
        )
        let body = entry.requestBody()
        store.applyLocalProgress(itemID: itemID, seconds: sec, duration: dur, finished: isDone)

        var bgTaskID: UIBackgroundTaskIdentifier = .invalid
        if useBackgroundTask {
            bgTaskID = UIApplication.shared.beginBackgroundTask(withName: "CinemaSaveProgress") {
                if bgTaskID != .invalid {
                    UIApplication.shared.endBackgroundTask(bgTaskID)
                    bgTaskID = .invalid
                }
            }
            // 先落本地待同步队列，确保就算系统强杀后台也能在下次回前台补传
            CinemaPendingProgressStore.shared.enqueue(entry)
        }

        let prev = progressTail
        progressTail = Task { @MainActor [weak self] in
            defer {
                if bgTaskID != .invalid {
                    UIApplication.shared.endBackgroundTask(bgTaskID)
                    bgTaskID = .invalid
                }
            }
            await prev?.value
            guard let self, !Task.isCancelled, self.store.authEpoch == epoch, let client = self.store.client else { return }
            do {
                try await client.postVoid("api/cinema/progress", json: body)
                CinemaPendingProgressStore.shared.remove(server: server, itemID: itemID)
                if isDone { self.savedFinishedForWatch = curWatch }
                if refreshStoreAfter && self.store.authEpoch == epoch {
                    await self.store.refreshAfterPlayback(itemID: itemID)
                }
            } catch {
                CinemaPendingProgressStore.shared.enqueue(entry)
            }
        }
    }

    private func loadExternalSubtitles(subs: [CinemaSubtitleMeta], itemID: String, sourceID: String, sessionID: Int) async {
        guard let client = store.client, let dir = subDir else { return }
        let results: [(Int, CinemaSubtitleMeta, String, String)] = await withTaskGroup(of: (Int, CinemaSubtitleMeta, String, String)?.self) { group in
            for (idx, s) in subs.enumerated() {
                let ext = (s.codec == "ass" || s.codec == "ssa") ? "ass" : "srt"
                let path = "api/cinema/sub/\(esc(itemID))/\(esc(sourceID))/\(s.index).\(ext)"
                group.addTask {
                    guard let text = try? await client.getText(path), !text.isEmpty else { return nil }
                    return (idx, s, ext, text)
                }
            }
            var out: [(Int, CinemaSubtitleMeta, String, String)] = []
            for await r in group { if let r { out.append(r) } }
            return out.sorted { $0.0 < $1.0 }
        }
        guard sessionSeq == sessionID, let mpv = core else { return }
        for (idx, meta, ext, text) in results {
            let file = dir.appendingPathComponent("init-\(idx).\(ext)")
            guard (try? text.write(to: file, atomically: true, encoding: .utf8)) != nil else { continue }
            let hasZh = mpv.tracks("sub").contains {
                CinemaPlaybackPolicy.isChineseSubtitleTrack(lang: $0.lang, label: $0.label)
            }
            mpv.command(["sub-add", file.path, idx == 0 && !hasZh ? "select" : "auto", meta.label, meta.lang])
        }
        applySeriesTrackPrefs()
        refreshTracks()
        updateMovableTextFlag()
    }

    func searchOnlineSubtitles(lang: String = "chi") {
        guard let info = currentInfo, let client = store.client else { return }
        subSearchSeq += 1
        let seq = subSearchSeq
        subSearching = true
        subSearchError = ""
        subSearchItems = []
        Task {
            do {
                let res = try await client.get("api/cinema/sub/search/\(esc(info.id))?lang=\(esc(lang))", as: CinemaSubSearchResponse.self, owner: true)
                guard subSearchSeq == seq else { return }
                subSearching = false
                subSearchItems = res.items.map {
                    CinemaIOSRemoteSubItem(id: $0.id, name: $0.name, provider: $0.provider, format: $0.format, lang: $0.lang.isEmpty ? lang : $0.lang, matchNote: $0.matchNote ?? "")
                }
            } catch {
                guard subSearchSeq == seq else { return }
                subSearching = false
                subSearchError = error.localizedDescription
            }
        }
    }

    func downloadOnlineSubtitle(_ sub: CinemaIOSRemoteSubItem, secondary: Bool = false) {
        guard let info = currentInfo, let client = store.client, let dir = subDir, !subDownloading else { return }
        let sid = sessionSeq
        subDownloading = true
        showHUD("正在下载字幕…", symbol: "arrow.down.circle", seconds: 4)
        Task {
            defer { subDownloading = false }
            do {
                let prevIndices = Set(info.subtitles.map(\.index))
                let res = try await client.post("api/cinema/sub/download/\(esc(info.id))", json: ["subtitle_id": sub.id], as: CinemaSubDownloadResponse.self)
                guard sessionSeq == sid, let mpv = core else { return }
                let added = res.subtitles.first(where: { !prevIndices.contains($0.index) && $0.external })
                    ?? res.subtitles.reversed().first(where: \.external)
                guard let added else {
                    showHUD("字幕已入库，重开生效", symbol: "checkmark.circle")
                    return
                }
                let ext = (added.codec == "ass" || added.codec == "ssa") ? "ass" : "srt"
                let srcID = res.source ?? info.source
                let text = try await client.getText("api/cinema/sub/\(esc(info.id))/\(esc(srcID))/\(added.index).\(ext)")
                guard sessionSeq == sid else { return }
                extraSubCounter += 1
                let file = dir.appendingPathComponent("online-\(extraSubCounter).\(ext)")
                let prevIDs = Set(mpv.tracks("sub").map(\.id))
                try text.write(to: file, atomically: true, encoding: .utf8)
                mpv.command(["sub-add", file.path, secondary ? "auto" : "select", added.label, added.lang])
                refreshTracks()
                let newTrack = subTracks.first(where: { !prevIDs.contains($0.id) }) ?? subTracks.last
                if secondary, let newTrack {
                    selectSubTrack(newTrack.id, secondary: true)
                } else if let newTrack {
                    let tok = !newTrack.lang.isEmpty ? newTrack.lang : newTrack.label
                    saveLocalAndRemotePref("sub_lang", value: tok)
                }
                updateMovableTextFlag()
                showHUD(secondary ? "已叠加次字幕：\(added.label)" : "已载入字幕：\(added.label)", symbol: "captions.bubble.fill")
            } catch {
                showHUD("字幕下载失败", symbol: "exclamationmark.triangle")
            }
        }
    }

    func requestDanmakuLoad(query: String?, sourceKey: String?) {
        guard let info = currentInfo, let client = store.client else { return }
        danmakuSeq += 1
        let seq = danmakuSeq
        danmakuLoading = true
        danmakuError = ""
        Task {
            var comps = URLComponents()
            var qItems: [URLQueryItem] = []
            if let query, !query.isEmpty { qItems.append(URLQueryItem(name: "q", value: query)) }
            if let sourceKey, !sourceKey.isEmpty { qItems.append(URLQueryItem(name: "source_key", value: sourceKey)) }
            comps.queryItems = qItems.isEmpty ? nil : qItems
            let qs = comps.percentEncodedQuery.map { "?\($0)" } ?? ""
            do {
                let res = try await client.get("api/cinema/danmaku/\(esc(info.id))\(qs)", as: CinemaDanmakuResponse.self)
                guard danmakuSeq == seq else { return }
                danmakuLoading = false
                let rows = res.items.map { CinemaDanmakuItem(t: $0.t, m: $0.m, c: $0.c, s: $0.s) }
                danmakuCandidates = res.candidates.map {
                    CinemaDanmakuCandidate(sourceKey: $0.sourceKey, sourceTag: $0.sourceTag, title: $0.title, danmakuCount: $0.danmakuCount, duration: $0.duration)
                }
                danmakuMatchedTitle = res.matchedTitle
                danmakuCount = res.totalCount
                danmakuError = res.ok ? "" : (res.error ?? "未匹配到弹幕")
                danmakuView.load(rows, at: position)
                if introEnd == nil, let dmIntro = CinemaDanmakuIntroDetector.detect(items: rows, duration: duration), let end = dmIntro.end {
                    introStart = dmIntro.start
                    introEnd = end
                }
            } catch {
                guard danmakuSeq == seq else { return }
                danmakuLoading = false
                danmakuError = error.localizedDescription
            }
        }
    }

    // MARK: - 本剧偏好同步（对齐 macOS /api/cinema/prefs/{series_id}）

    private func saveLocalAndRemotePref(_ key: String, value: String) {
        if let sid = currentInfo?.seriesId, !sid.isEmpty {
            UserDefaults.standard.set(value, forKey: "cinema.ios.series.\(sid).\(key)")
        }
        pushSeriesPref([key: value])
    }

    private func readSeriesPref(_ key: String, remoteFallback: String?) -> String {
        if let remoteFallback, !remoteFallback.isEmpty { return remoteFallback }
        guard let sid = currentInfo?.seriesId, !sid.isEmpty else { return "" }
        return UserDefaults.standard.string(forKey: "cinema.ios.series.\(sid).\(key)") ?? ""
    }

    private func applySeriesTrackPrefs() {
        guard let mpv = core else { return }
        let sp = currentInfo?.seriesPrefs
        let audioTracks = mpv.tracks("audio")
        let audioPref = readSeriesPref("audio_lang", remoteFallback: sp?.audioLang)
        if !audioPref.isEmpty, let hit = audioTracks.first(where: { $0.lang == audioPref || $0.label == audioPref }) {
            if !hit.selected { mpv.set("aid", hit.id) }
        } else {
            let candidates = audioTracks.map {
                CinemaAudioTrackCandidate(id: $0.id, label: $0.label, lang: $0.lang, selected: $0.selected)
            }
            if let bestId = CinemaPlaybackPolicy.preferredOriginalAudioTrack(
                tracks: candidates,
                originalLanguage: currentInfo?.originalLanguage
            ), audioTracks.first(where: { $0.id == bestId })?.selected != true {
                mpv.set("aid", bestId)
            }
        }
        let subPref = readSeriesPref("sub_lang", remoteFallback: sp?.subLang)
        if subPref == "no" {
            mpv.set("sid", "no")
        } else if !subPref.isEmpty, let hit = mpv.tracks("sub").first(where: { $0.lang == subPref || $0.label == subPref }) {
            mpv.set("sid", hit.id)
        }
        let secPref = readSeriesPref("sec_sub_lang", remoteFallback: sp?.secSubLang)
        if secPref == "no" {
            mpv.set("secondary-sid", "no")
        } else if !secPref.isEmpty {
            let primaryID = mpv.string("sid") ?? ""
            if let hit = mpv.tracks("sub").first(where: { $0.id != primaryID && ($0.lang == secPref || $0.label == secPref) }) {
                mpv.set("secondary-sid", hit.id)
            }
        }
    }

    private func pushSeriesPref(_ patch: [String: Any]) {
        guard let sid = currentInfo?.seriesId, !sid.isEmpty, let client = store.client else { return }
        let epoch = store.authEpoch
        let body = patch
        Task { @MainActor [weak self] in
            guard let self, self.store.authEpoch == epoch else { return }
            try? await client.postVoid("api/cinema/prefs/\(self.esc(sid))", json: body)
        }
    }

    private func scheduleSubDelaySync(seriesID: String, itemID: String, offset: Double) {
        if let pending = pendingSubDelaySync, pending.seriesID != seriesID || pending.itemID != itemID {
            flushSubDelaySync()
        }
        pendingSubDelaySync = (seriesID, itemID, offset)
        subDelaySyncTask?.cancel()
        subDelaySyncTask = Task { [weak self] in
            do { try await Task.sleep(for: .milliseconds(600)) } catch { return }
            self?.flushSubDelaySync()
        }
    }

    private func flushSubDelaySync() {
        subDelaySyncTask?.cancel()
        subDelaySyncTask = nil
        guard let pending = pendingSubDelaySync else { return }
        pendingSubDelaySync = nil
        guard let client = store.client else { return }
        let epoch = store.authEpoch
        let prev = offsetTail
        offsetTail = Task { @MainActor [weak self] in
            await prev?.value
            guard let self, !Task.isCancelled, self.store.authEpoch == epoch else { return }
            try? await client.postVoid("api/cinema/prefs/\(self.esc(pending.seriesID))", json: [
                "sub_offset_item": pending.itemID,
                "sub_offset": pending.offset,
            ])
        }
    }

    // MARK: - 音频会话与锁屏控制

    private func configureAudioSession() {
        let session = AVAudioSession.sharedInstance()
        try? session.setCategory(.playback, mode: .moviePlayback, options: [.allowAirPlay, .allowBluetoothA2DP])
        try? session.setActive(true)
    }

    private func installInterruptionObserver() {
        if interruptionObserver == nil {
            interruptionObserver = NotificationCenter.default.addObserver(
                forName: AVAudioSession.interruptionNotification,
                object: nil,
                queue: .main
            ) { [weak self] note in
                guard let info = note.userInfo,
                      let raw = info[AVAudioSessionInterruptionTypeKey] as? UInt,
                      let type = AVAudioSession.InterruptionType(rawValue: raw) else { return }
                let optsRaw = (info[AVAudioSessionInterruptionOptionKey] as? UInt) ?? 0
                let opts = AVAudioSession.InterruptionOptions(rawValue: optsRaw)
                Task { @MainActor [weak self] in
                    if type == .began {
                        self?.setPaused(true)
                    } else if type == .ended, opts.contains(.shouldResume) {
                        self?.setPaused(false)
                    }
                }
            }
        }
        if routeChangeObserver == nil {
            routeChangeObserver = NotificationCenter.default.addObserver(
                forName: AVAudioSession.routeChangeNotification,
                object: nil,
                queue: .main
            ) { [weak self] note in
                guard let raw = note.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt,
                      let reason = AVAudioSession.RouteChangeReason(rawValue: raw),
                      reason == .oldDeviceUnavailable else { return }
                Task { @MainActor [weak self] in
                    self?.setPaused(true)
                }
            }
        }
        // iOS 严禁后台提交 Metal CommandBuffer：
        // 必须在 willResignActive 阶段即同步停用视频输出（零 Task 异步跳帧间隙），退后台同步保活上报断点，回前台再恢复渲染。
        if resignActiveObserver == nil {
            resignActiveObserver = NotificationCenter.default.addObserver(
                forName: UIApplication.willResignActiveNotification,
                object: nil,
                queue: .main
            ) { [weak self] _ in
                MainActor.assumeIsolated {
                    guard let self, self.isPresenting else { return }
                    self.onWillResignActive?()
                    self.core?.set("vid", "no")
                    self.videoDisabledForInactive = true
                    self.flushSubDelaySync()
                }
            }
        }
        if backgroundObserver == nil {
            backgroundObserver = NotificationCenter.default.addObserver(
                forName: UIApplication.didEnterBackgroundNotification,
                object: nil,
                queue: .main
            ) { [weak self] _ in
                MainActor.assumeIsolated {
                    guard let self, self.isPresenting else { return }
                    self.onWillResignActive?()
                    if !self.videoDisabledForInactive {
                        self.core?.set("vid", "no")
                        self.videoDisabledForInactive = true
                    }
                    self.flushSubDelaySync()
                    self.enqueueSaveProgress(finished: self.ended, force: true, useBackgroundTask: true)
                }
            }
        }
        if foregroundObserver == nil {
            foregroundObserver = NotificationCenter.default.addObserver(
                forName: UIApplication.willEnterForegroundNotification,
                object: nil,
                queue: .main
            ) { [weak self] _ in
                MainActor.assumeIsolated {
                    self?.restoreVideoOutputIfNeeded()
                }
            }
        }
        if activeObserver == nil {
            activeObserver = NotificationCenter.default.addObserver(
                forName: UIApplication.didBecomeActiveNotification,
                object: nil,
                queue: .main
            ) { [weak self] _ in
                MainActor.assumeIsolated {
                    self?.restoreVideoOutputIfNeeded()
                }
            }
        }
    }

    private func restoreVideoOutputIfNeeded() {
        guard isPresenting, videoDisabledForInactive else { return }
        videoDisabledForInactive = false
        core?.set("vid", "auto")
        videoView.syncDrawableSize()
        core?.requestSurfaceResizeWakeup()
    }

    private func removeInterruptionObserver() {
        if let o = interruptionObserver { NotificationCenter.default.removeObserver(o); interruptionObserver = nil }
        if let o = routeChangeObserver { NotificationCenter.default.removeObserver(o); routeChangeObserver = nil }
        if let o = resignActiveObserver { NotificationCenter.default.removeObserver(o); resignActiveObserver = nil }
        if let o = activeObserver { NotificationCenter.default.removeObserver(o); activeObserver = nil }
        if let o = backgroundObserver { NotificationCenter.default.removeObserver(o); backgroundObserver = nil }
        if let o = foregroundObserver { NotificationCenter.default.removeObserver(o); foregroundObserver = nil }
    }

    private func setupRemoteCommands() {
        guard mediaCommandTokens.isEmpty else { return }
        let rc = MPRemoteCommandCenter.shared()
        func reg(_ cmd: MPRemoteCommand, _ block: @escaping (MPRemoteCommandEvent) -> MPRemoteCommandHandlerStatus) {
            cmd.isEnabled = true
            mediaCommandTokens.append((cmd, cmd.addTarget(handler: block)))
        }
        reg(rc.playCommand) { [weak self] _ in self?.setPaused(false); return .success }
        reg(rc.pauseCommand) { [weak self] _ in self?.setPaused(true); return .success }
        reg(rc.togglePlayPauseCommand) { [weak self] _ in self?.togglePause(); return .success }
        reg(rc.nextTrackCommand) { [weak self] _ in
            guard let self, self.currentInfo?.next != nil else { return .commandFailed }
            self.playNext(); return .success
        }
        reg(rc.previousTrackCommand) { [weak self] _ in
            guard let self, self.currentInfo?.prev != nil else { return .commandFailed }
            self.playPrev(); return .success
        }
        reg(rc.changePlaybackPositionCommand) { [weak self] ev in
            guard let ev = ev as? MPChangePlaybackPositionCommandEvent else { return .commandFailed }
            self?.seekAbsolute(ev.positionTime); return .success
        }
    }

    private func teardownRemoteCommands() {
        for (cmd, tok) in mediaCommandTokens { cmd.removeTarget(tok) }
        mediaCommandTokens.removeAll()
        MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
        MPNowPlayingInfoCenter.default().playbackState = .stopped
    }

    private func loadNowPlayingArtwork(for info: CinemaPlayInfo, sessionID: Int) {
        let candidateRaw: String? = {
            if let bg = info.backdrop, !bg.isEmpty { return bg }
            if let epStill = info.episodes.first(where: { $0.id == info.id })?.still, !epStill.isEmpty { return epStill }
            if let detailPoster = store.currentDetail?.poster, !detailPoster.isEmpty { return detailPoster }
            if let cardPoster = store.continueItems.first(where: { $0.id == info.id || $0.seriesId == info.seriesId })?.poster, !cardPoster.isEmpty {
                return cardPoster
            }
            return nil
        }()
        guard let raw = candidateRaw, let url = CinemaImageBridge.shared.url(raw) else {
            nowPlayingArtwork = nil
            artworkLoadedURL = nil
            return
        }
        if artworkLoadedURL == raw, nowPlayingArtwork != nil { return }
        artworkLoadedURL = raw
        nowPlayingArtwork = nil
        SDWebImageManager.shared.loadImage(
            with: url,
            options: [.retryFailed, .scaleDownLargeImages, .handleCookies],
            progress: nil
        ) { [weak self] img, _, _, _, finished, _ in
            guard finished, let img else { return }
            Task { @MainActor [weak self] in
                guard let self, self.sessionSeq == sessionID, self.artworkLoadedURL == raw else { return }
                self.nowPlayingArtwork = MPMediaItemArtwork(boundsSize: img.size) { _ in img }
                self.updateNowPlaying()
            }
        }
    }

    private func updateNowPlaying() {
        guard isPresenting else { return }
        let rc = MPRemoteCommandCenter.shared()
        rc.nextTrackCommand.isEnabled = currentInfo?.next != nil
        rc.previousTrackCommand.isEnabled = currentInfo?.prev != nil
        var info: [String: Any] = [
            MPMediaItemPropertyTitle: displayTitle,
            MPNowPlayingInfoPropertyElapsedPlaybackTime: position,
            MPNowPlayingInfoPropertyPlaybackRate: isPaused ? 0.0 : speed,
        ]
        if !seriesName.isEmpty { info[MPMediaItemPropertyArtist] = seriesName }
        if duration > 0 { info[MPMediaItemPropertyPlaybackDuration] = duration }
        if let artwork = nowPlayingArtwork { info[MPMediaItemPropertyArtwork] = artwork }
        MPNowPlayingInfoCenter.default().nowPlayingInfo = info
        MPNowPlayingInfoCenter.default().playbackState = isPaused ? .paused : .playing
    }

    private func startTelemetryTimer() {
        telemetryTimer?.invalidate()
        telemetryTimer = Timer.scheduledTimer(withTimeInterval: 1.0, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self, let mpv = self.core, self.isPresenting else { return }
                let hdrOn = (mpv.string("video-params/gamma") ?? "srgb") != "srgb"
                let t = mpv.mediaTelemetry(hdrOn: hdrOn)
                self.liveTelemetryLine = t.compactLine
                self.detailedStatsText = mpv.mediaStats(hdrOn: hdrOn)
            }
        }
    }

    private func esc(_ s: String) -> String {
        CinemaPlaybackPolicy.escapePathSegment(s)
    }
}
