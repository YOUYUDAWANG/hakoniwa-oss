import AppKit
import AVFoundation
import CoreAudio
import CryptoKit
import Foundation
import MediaPlayer
import PDFKit

/// Mac 听书磁盘音频缓存（存于账号/缓存目录 `BookTTSAudio/`，默认 500 MB 自动 LRU 淘汰）。
final class BookTTSDiskCache: @unchecked Sendable {
    static let defaultMaxBytes: Int64 = 500 * 1024 * 1024

    let directory: URL
    let maxBytes: Int64
    private let fm: FileManager
    private let lock = NSLock()

    init(directory: URL, maxBytes: Int64 = BookTTSDiskCache.defaultMaxBytes, fileManager: FileManager = .default) {
        self.directory = directory
        self.maxBytes = max(1, maxBytes)
        self.fm = fileManager
    }

    static func cacheKey(
        bookId: Int,
        chapterIndex: Int,
        model: String,
        voice: String,
        lang: String,
        role: String,
        actingLevel: Int,
        styleCaption: String,
        text: String,
        pronunciationToken: String
    ) -> String {
        let raw = [
            "\(bookId)",
            "\(chapterIndex)",
            model,
            voice,
            lang,
            role,
            "\(actingLevel)",
            styleCaption,
            pronunciationToken,
            text,
        ].joined(separator: "\u{1F}")
        let digest = SHA256.hash(data: Data(raw.utf8))
        return digest.map { String(format: "%02x", $0) }.joined()
    }

    func fileURL(forKey key: String) -> URL {
        directory.appendingPathComponent("\(key).audio")
    }

    func load(forKey key: String) -> Data? {
        lock.lock()
        defer { lock.unlock() }
        let url = fileURL(forKey: key)
        guard fm.fileExists(atPath: url.path),
              let data = try? Data(contentsOf: url),
              !data.isEmpty else { return nil }
        // 更新修改时间作为 LRU 访问戳
        try? fm.setAttributes([.modificationDate: Date()], ofItemAtPath: url.path)
        return data
    }

    func store(_ data: Data, forKey key: String) {
        guard !data.isEmpty else { return }
        lock.lock()
        defer { lock.unlock() }
        if !fm.fileExists(atPath: directory.path) {
            try? fm.createDirectory(at: directory, withIntermediateDirectories: true)
            BookLocalStore.excludeFromBackup(directory)
        }
        let target = fileURL(forKey: key)
        do {
            try data.write(to: target, options: .atomic)
            try? fm.setAttributes([.modificationDate: Date()], ofItemAtPath: target.path)
            BookLocalStore.excludeFromBackup(target)
        } catch {
            return
        }
        evictIfNeededLocked(preserving: target.lastPathComponent)
    }

    func totalSize() -> Int64 {
        lock.lock()
        defer { lock.unlock() }
        return entriesLocked().reduce(0) { $0 + $1.size }
    }

    func clearAll() {
        lock.lock()
        defer { lock.unlock() }
        guard let items = try? fm.contentsOfDirectory(at: directory, includingPropertiesForKeys: nil) else { return }
        for item in items {
            try? fm.removeItem(at: item)
        }
    }

    private struct Entry {
        let url: URL
        let size: Int64
        let modifiedAt: Date
    }

    private func entriesLocked() -> [Entry] {
        guard let items = try? fm.contentsOfDirectory(
            at: directory,
            includingPropertiesForKeys: [.isRegularFileKey, .fileSizeKey, .contentModificationDateKey],
            options: [.skipsHiddenFiles]
        ) else { return [] }
        return items.compactMap { url -> Entry? in
            guard url.pathExtension == "audio" || url.pathExtension == "mp3" else { return nil }
            guard let rv = try? url.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey, .contentModificationDateKey]),
                  rv.isRegularFile == true else { return nil }
            return Entry(
                url: url,
                size: Int64(rv.fileSize ?? 0),
                modifiedAt: rv.contentModificationDate ?? .distantPast
            )
        }
    }

    private func evictIfNeededLocked(preserving newestName: String) {
        var entries = entriesLocked()
        var total = entries.reduce(Int64(0)) { $0 + $1.size }
        guard total > maxBytes else { return }
        entries.sort { a, b in
            if a.modifiedAt != b.modifiedAt { return a.modifiedAt < b.modifiedAt }
            return a.url.lastPathComponent < b.url.lastPathComponent
        }
        for entry in entries where total > maxBytes {
            if entry.url.lastPathComponent == newestName && entries.count > 1 { continue }
            if (try? fm.removeItem(at: entry.url)) != nil {
                total -= entry.size
            }
        }
    }
}

/// Mac 原生广播剧听书引擎（对齐 iPhone 书箱 `BookTTSPlayer`）：
/// - 在线优先调用箱庭 `/api/books/{id}/tts/chapter`、`/tts/script` 与 `/tts/synthesize`
///   （支持 Irodori v5 / Fish S3 Pro / Fish S2.1 / Edge Neural 免费声线，多角色自动分声线、旁白/对白感情强度、换人停顿与逐字进度染色）；
/// - 离线或网络异常自动退回本机 EPUB/PDF 句子提取 + 系统 `AVSpeechSynthesizer`；
/// - 支持慢听 0.8×、单句循环、睡眠定时 / 本章读完停止、跨章自动续播、发音词典即时生效与 macOS 媒体中心控制。
@Observable
@MainActor
final class BookTTSPlayer: NSObject {
    typealias AudioProvider = @MainActor (_ bookId: Int, _ sentence: ReaderTTSSentence, _ lang: String, _ model: String, _ voice: String) async throws -> Data
    typealias ChapterLoader = @MainActor (_ book: LibraryBook, _ chapterIndex: Int) async -> (title: String, sentences: [ReaderTTSSentence], totalChapters: Int)?

    static let rates: [Double] = [0.75, 0.85, 1.0, 1.15, 1.25, 1.5, 1.75, 2.0]

    nonisolated static func rateLabel(_ rate: Double) -> String {
        rate.formatted(.number.precision(.fractionLength(0...2)).locale(Locale(identifier: "en_US_POSIX"))) + "×"
    }

    // MARK: - 播放与舞台状态

    var isActive = false
    var isPlaying = false
    var isBuffering = false
    var isDramaStagePresented = false
    var activeBook: LibraryBook?
    var activeBookArtwork: ShuxiImage?
    var activeChapterIndex = 0
    var activeChapterTitle = ""
    var totalChapters = 0
    var currentSentenceIndex = 0
    var sentencesSnapshot: [ReaderTTSSentence] = []
    var spokenCount = 0
    var statusMessage: String?
    var usingOfflineFallback = false
    var fallbackReason: String?

    // MARK: - 广播剧多角色台本状态

    var scriptLoading = false
    var prepareStatus: BookTTSPrepareStatus? = nil
    var chapterSpeakers: [BookTTSSpeakerInfo] = []
    var sentenceSpeakers: [Int: String] = [:]
    var speakerCast: [String: String] = [:]
    var sentenceStyleCaptions: [Int: String] = [:]
    var sentenceIrodoriLines: [Int: String] = [:]

    // MARK: - 慢听 / 单句循环 / 定时停止

    var slowReplayActive = false
    var sentenceLoop = false
    var sleepAtChapterEnd = false
    var sleepRemainingSeconds: Int?

    // MARK: - 持久化听读偏好

    var selectedModel: String = UserDefaults.standard.string(forKey: "hk.mac.tts.model") ?? "s3-pro-free" {
        didSet {
            UserDefaults.standard.set(selectedModel, forKey: "hk.mac.tts.model")
            invalidateAudioCache()
        }
    }
    var selectedVoice: String = UserDefaults.standard.string(forKey: "hk.mac.tts.voice") ?? "" {
        didSet {
            UserDefaults.standard.set(selectedVoice, forKey: "hk.mac.tts.voice")
            invalidateAudioCache()
        }
    }
    var dialogueVoice: String = UserDefaults.standard.string(forKey: "hk.mac.tts.dialogueVoice") ?? "" {
        didSet {
            UserDefaults.standard.set(dialogueVoice, forKey: "hk.mac.tts.dialogueVoice")
            invalidateAudioCache()
        }
    }
    var multiVoice: Bool = {
        UserDefaults.standard.object(forKey: "hk.mac.tts.multiVoice") as? Bool ?? true
    }() {
        didSet {
            UserDefaults.standard.set(multiVoice, forKey: "hk.mac.tts.multiVoice")
            invalidateAudioCache()
        }
    }
    var dualVoice: Bool = {
        UserDefaults.standard.object(forKey: "hk.mac.tts.dualVoice") as? Bool ?? true
    }() {
        didSet {
            UserDefaults.standard.set(dualVoice, forKey: "hk.mac.tts.dualVoice")
            invalidateAudioCache()
        }
    }
    var emotionTags: Bool = {
        UserDefaults.standard.object(forKey: "hk.mac.tts.emotionTags") as? Bool ?? true
    }() {
        didSet {
            UserDefaults.standard.set(emotionTags, forKey: "hk.mac.tts.emotionTags")
            invalidateAudioCache()
        }
    }
    var narrationLevel: Int = {
        UserDefaults.standard.object(forKey: "hk.mac.tts.narrationLevel") as? Int ?? 1
    }() {
        didSet {
            UserDefaults.standard.set(narrationLevel, forKey: "hk.mac.tts.narrationLevel")
            invalidateAudioCache()
        }
    }
    var dialogueLevel: Int = {
        UserDefaults.standard.object(forKey: "hk.mac.tts.dialogueLevel") as? Int ?? 2
    }() {
        didSet {
            UserDefaults.standard.set(dialogueLevel, forKey: "hk.mac.tts.dialogueLevel")
            invalidateAudioCache()
        }
    }
    var speakerPauseMs: Int = {
        UserDefaults.standard.object(forKey: "hk.mac.tts.speakerPauseMs") as? Int ?? 240
    }() {
        didSet { UserDefaults.standard.set(speakerPauseMs, forKey: "hk.mac.tts.speakerPauseMs") }
    }
    var playbackRate: Double = {
        let saved = UserDefaults.standard.double(forKey: "hk.mac.tts.rate")
        return saved > 0.4 ? saved : 1.0
    }() {
        didSet {
            UserDefaults.standard.set(playbackRate, forKey: "hk.mac.tts.rate")
            if !slowReplayActive {
                audioPlayer?.rate = Float(playbackRate)
            }
            updateNowPlayingInfo()
        }
    }

    var isEdgeEngine: Bool { resolvedSafeModel() == "edge-neural" }

    var currentBookLangCode: String {
        guard let book = activeBook else { return "ja" }
        let sample = currentSentence?.text ?? sentencesSnapshot.first?.text ?? book.title
        return resolvedLanguage(for: book, text: sample)
    }

    var currentSentence: ReaderTTSSentence? {
        guard currentSentenceIndex >= 0, currentSentenceIndex < sentencesSnapshot.count else { return nil }
        return sentencesSnapshot[currentSentenceIndex]
    }

    var canGoPrevChapter: Bool { activeChapterIndex > 0 }
    var canGoNextChapter: Bool { totalChapters == 0 || activeChapterIndex + 1 < totalChapters }

    var estimatedRemainingMinutes: Int {
        guard !sentencesSnapshot.isEmpty, currentSentenceIndex < sentencesSnapshot.count else { return 0 }
        let remainingChars = sentencesSnapshot[currentSentenceIndex...].reduce(0) { $0 + $1.text.count }
        let charsPerSec = (currentBookLangCode == "en" ? 15.0 : 5.2) * max(0.6, playbackRate)
        let secs = Double(remainingChars) / charsPerSec
        return max(1, Int((secs / 60.0).rounded()))
    }

    var effectiveRate: Double {
        slowReplayActive ? 0.8 : playbackRate
    }

    /// 供自动化测试注入本地音频（避免触发真实网络或付费语音）。
    @ObservationIgnored var customAudioProvider: AudioProvider?
    @ObservationIgnored var customChapterLoader: ChapterLoader?
    /// 测试或外部监听：每播放完一句 / 跨章时回调。
    @ObservationIgnored var onProgressAdvanced: ((Int, Int) -> Void)?

    @ObservationIgnored private weak var boundLife: ShuxiModel?
    @ObservationIgnored private var audioPlayer: AVAudioPlayer?
    @ObservationIgnored private var preparedNextPlayer: (index: Int, player: AVAudioPlayer)?
    @ObservationIgnored private var speechSynth: AVSpeechSynthesizer?
    @ObservationIgnored private var activeUtterance: AVSpeechUtterance?
    @ObservationIgnored private var chapterLoadTask: Task<Void, Never>?
    @ObservationIgnored private var playbackTask: Task<Void, Never>?
    @ObservationIgnored private var scriptTask: Task<Void, Never>?
    @ObservationIgnored private var spokenTickerTask: Task<Void, Never>?
    @ObservationIgnored private var sleepTimerTask: Task<Void, Never>?
    @ObservationIgnored private var prefetchTasks: [Int: Task<Data?, Never>] = [:]
    @ObservationIgnored private var audioCache: [Int: Data] = [:]
    @ObservationIgnored private(set) var diskCache: BookTTSDiskCache = BookTTSDiskCache(directory: BookLocalStore.shared.ttsCacheDir)
    @ObservationIgnored private var customDiskCachePinned = false
    @ObservationIgnored private var pronunciationEpoch = 0
    private static let maxAudioCacheEntries = 24
    private static let ttsSentenceResumeKeyPrefix = "example.com.tts.resume.v1."
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private var commandsRegistered = false
    @ObservationIgnored private var startedListeningAt = Date()
    @ObservationIgnored nonisolated(unsafe) private var sleepObserver: NSObjectProtocol?
    @ObservationIgnored nonisolated(unsafe) private var terminateObserver: NSObjectProtocol?
    @ObservationIgnored nonisolated(unsafe) private var audioRouteListener: AudioObjectPropertyListenerBlock?

    override init() {
        super.init()
        installSystemPlaybackObservers()
    }

    deinit {
        if let sleepObserver {
            NSWorkspace.shared.notificationCenter.removeObserver(sleepObserver)
        }
        if let terminateObserver {
            NotificationCenter.default.removeObserver(terminateObserver)
        }
        if let audioRouteListener {
            var addr = AudioObjectPropertyAddress(
                mSelector: kAudioHardwarePropertyDefaultOutputDevice,
                mScope: kAudioObjectPropertyScopeGlobal,
                mElement: kAudioObjectPropertyElementMain
            )
            AudioObjectRemovePropertyListenerBlock(
                AudioObjectID(kAudioObjectSystemObject),
                &addr,
                DispatchQueue.main,
                audioRouteListener
            )
        }
    }

    func configureDiskCache(directory: URL, maxBytes: Int64 = BookTTSDiskCache.defaultMaxBytes, pinned: Bool = false) {
        diskCache = BookTTSDiskCache(directory: directory, maxBytes: maxBytes)
        customDiskCachePinned = pinned
    }

    private func installSystemPlaybackObservers() {
        sleepObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.willSleepNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor in
                self?.handleSystemSleepNotification()
            }
        }

        // ⌘Q 退出前同步落盘当前句号断点与累计听书时长（必须在委托 flushAllOfflineBookData 前入队）。
        terminateObserver = NotificationCenter.default.addObserver(
            forName: .shuxiWillTerminateFlushReaders,
            object: nil,
            queue: nil
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                self?.flushForTermination()
            }
        }

        var addr = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDefaultOutputDevice,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        let block: AudioObjectPropertyListenerBlock = { [weak self] _, _ in
            Task { @MainActor in
                self?.handleAudioRouteChanged()
            }
        }
        let status = AudioObjectAddPropertyListenerBlock(
            AudioObjectID(kAudioObjectSystemObject),
            &addr,
            DispatchQueue.main,
            block
        )
        if status == noErr {
            audioRouteListener = block
        }
    }

    func handleSystemSleepNotification() {
        guard isActive && isPlaying else { return }
        pause()
        statusMessage = "系统休眠，听读已暂停"
    }

    func handleAudioRouteChanged() {
        guard isActive && isPlaying else { return }
        pause()
        statusMessage = "音频输出设备已切换，听读已暂停"
    }

    func flushForTermination() {
        guard isActive else { return }
        reportListeningProgress(chapterMoved: false)
    }

    func isPlayingBook(_ bookId: Int) -> Bool {
        isActive && activeBook?.id == bookId
    }

    func presentDramaStage() {
        guard isActive else { return }
        isDramaStagePresented = true
    }

    func dismissDramaStage() {
        isDramaStagePresented = false
    }

    // MARK: - 角色名与声线解析

    func speakerName(for sentence: ReaderTTSSentence) -> String {
        if multiVoice, let assigned = sentenceSpeakers[sentence.id], !assigned.isEmpty {
            return assigned
        }
        if dualVoice && sentence.isDialogue {
            return "对白"
        }
        return "旁白"
    }

    func resolvedVoiceForSentence(_ sentence: ReaderTTSSentence, lang: String, model: String) -> String {
        if multiVoice, let spk = sentenceSpeakers[sentence.id], !spk.isEmpty, spk != "旁白" {
            if let override = speakerCast[spk], !override.isEmpty {
                return override
            }
            if let info = chapterSpeakers.first(where: { $0.name == spk }), !info.voiceId.isEmpty {
                return info.voiceId
            }
        }
        if !multiVoice && dualVoice && sentence.isDialogue && !dialogueVoice.isEmpty {
            return dialogueVoice
        }
        return resolvedVoice(for: lang, model: model)
    }

    func setVoice(model: String, voiceId: String) {
        selectedModel = model
        selectedVoice = voiceId
        if isActive {
            replayFromCurrentAfterConfigChange()
        }
    }

    func setMultiVoice(enabled: Bool) {
        multiVoice = enabled
        if enabled, isActive, let book = activeBook, let life = boundLife {
            loadScriptInBackground(book: book, chapterIndex: activeChapterIndex, sentences: sentencesSnapshot, life: life, refresh: false)
        }
    }

    func setDualVoice(enabled: Bool, dialogueVoice: String? = nil) {
        dualVoice = enabled
        if let dialogueVoice { self.dialogueVoice = dialogueVoice }
    }

    func setActing(narration: Bool, level: Int) {
        if level <= 0 {
            if narration { narrationLevel = 0 } else { dialogueLevel = 0 }
            emotionTags = narrationLevel > 0 || dialogueLevel > 0
        } else {
            emotionTags = true
            if narration { narrationLevel = level } else { dialogueLevel = level }
        }
    }

    func overrideSpeakerVoice(speaker: String, voiceId: String) async {
        speakerCast[speaker] = voiceId
        invalidateAudioCache()
        guard let book = activeBook, book.id > 0, let life = boundLife else { return }
        if let res = await life.updateBookTTSCast(bookId: book.id, model: resolvedSafeModel(), speaker: speaker, voiceId: voiceId, reset: false) {
            speakerCast = res.cast
        }
        if isActive, let cur = currentSentence, speakerName(for: cur) == speaker {
            replayFromCurrentAfterConfigChange()
        }
    }

    func resetSpeakerCast() async {
        speakerCast = [:]
        invalidateAudioCache()
        guard let book = activeBook, book.id > 0, let life = boundLife else { return }
        if let res = await life.updateBookTTSCast(bookId: book.id, model: resolvedSafeModel(), reset: true) {
            speakerCast = res.cast
        }
        await refreshChapterScript()
    }

    func refreshChapterScript() async {
        guard isActive, let book = activeBook, let life = boundLife else { return }
        loadScriptInBackground(book: book, chapterIndex: activeChapterIndex, sentences: sentencesSnapshot, life: life, refresh: true)
    }

    /// 供发音词典增删后调用：立即失效本地音频缓存，确保下一句或重播立刻采用新读音。
    func onPronunciationDictionaryChanged() {
        pronunciationEpoch &+= 1
        invalidateAudioCache()
        if isActive && isPlaying {
            replayFromCurrentAfterConfigChange()
        }
    }

    // MARK: - 起播与播控

    /// 从指定书与章节起播（优先复用服务端分句，断网则直接从本机 EPUB/PDF 解析句子）。
    @discardableResult
    func start(
        book: LibraryBook,
        chapterIndex: Int,
        startSentence: Int = 0,
        life: ShuxiModel,
        openStage: Bool = false
    ) async -> Bool {
        boundLife = life
        if !customDiskCachePinned {
            let dir = life.books.local.ttsCacheDir
            if diskCache.directory.standardizedFileURL != dir.standardizedFileURL {
                diskCache = BookTTSDiskCache(directory: dir, maxBytes: diskCache.maxBytes)
            }
        }
        registerRemoteCommandsIfNeeded()
        generation &+= 1
        let startGen = generation
        chapterLoadTask?.cancel()
        chapterLoadTask = nil
        cancelPlaybackTasks()
        Task { await life.fetchTTSVoices() }

        let target = max(0, chapterIndex)
        isBuffering = true
        guard let loaded = await loadNonEmptyChapter(book: book, startingAt: target, life: life) else {
            if startGen == generation {
                isBuffering = false
                statusMessage = "当前章节没有可朗读的正文"
            }
            return false
        }
        guard startGen == generation else { return false }

        let gen = generation
        clearChapterScriptState()

        activeBook = book
        activeChapterIndex = loaded.chapterIndex
        activeChapterTitle = loaded.title
        totalChapters = max(loaded.totalChapters, loaded.chapterIndex + 1)
        sentencesSnapshot = loaded.sentences
        let resumedSentence: Int = {
            if startSentence > 0 { return startSentence }
            return Self.loadSavedSentenceIndex(bookId: book.id, chapterIndex: loaded.chapterIndex) ?? 0
        }()
        currentSentenceIndex = min(max(0, resumedSentence), max(0, loaded.sentences.count - 1))
        spokenCount = 0
        slowReplayActive = false
        usingOfflineFallback = false
        fallbackReason = nil
        isActive = true
        isPlaying = true
        statusMessage = nil
        startedListeningAt = Date()
        if openStage { isDramaStagePresented = true }

        // 异步加载封面供舞台模糊背景使用
        activeBookArtwork = life.books.cachedCover(book.id)
        if activeBookArtwork == nil {
            Task { @MainActor [weak self] in
                guard let self else { return }
                let img = await life.bookCover(book)
                if self.activeBook?.id == book.id {
                    self.activeBookArtwork = img
                }
            }
        }

        // 异步触发整书预编译，同时在起播前短等最多 1.8 秒让首窗分角台本就绪（对齐 iOS），减少前几句用旁白抢跑。
        if multiVoice && book.id > 0 && customChapterLoader == nil {
            Task { @MainActor [weak self] in
                guard let self else { return }
                let st = await life.triggerBookTTSPrepare(bookId: book.id, priorityChapter: loaded.chapterIndex)
                if self.activeBook?.id == book.id {
                    self.prepareStatus = st
                }
            }
            if customAudioProvider == nil {
                await awaitOpeningScript(book: book, chapterIndex: loaded.chapterIndex, sentences: loaded.sentences, life: life, generation: gen)
                guard gen == generation, isActive, isPlaying else { return false }
            } else {
                loadScriptInBackground(book: book, chapterIndex: loaded.chapterIndex, sentences: loaded.sentences, life: life, refresh: false)
            }
        }

        updateNowPlayingInfo()
        playSentence(at: currentSentenceIndex, generation: gen)
        return true
    }

    func togglePlayPause() {
        guard isActive else { return }
        if isPlaying {
            pause()
        } else {
            resume()
        }
    }

    func pause() {
        isPlaying = false
        isBuffering = false
        playbackTask?.cancel()
        playbackTask = nil
        chapterLoadTask?.cancel()
        chapterLoadTask = nil
        stopSpokenTicker()
        guard isActive else { return }
        audioPlayer?.pause()
        if let synth = speechSynth, synth.isSpeaking {
            synth.pauseSpeaking(at: .immediate)
        }
        reportListeningProgress(chapterMoved: false)
        updateNowPlayingInfo()
    }

    func resume() {
        guard isActive else { return }
        isPlaying = true
        startedListeningAt = Date()
        if let player = audioPlayer, !player.isPlaying {
            player.rate = Float(effectiveRate)
            player.play()
            startSpokenTicker(sentence: currentSentence, duration: player.duration)
            updateNowPlayingInfo()
            return
        }
        if let synth = speechSynth, synth.isPaused {
            synth.continueSpeaking()
            updateNowPlayingInfo()
            return
        }
        generation &+= 1
        playSentence(at: currentSentenceIndex, generation: generation)
    }

    func nextSentence() {
        guard isActive else { return }
        slowReplayActive = false
        let next = currentSentenceIndex + 1
        if next < sentencesSnapshot.count {
            jumpToSentence(next)
        } else {
            Task { await advanceChapter(delta: 1) }
        }
    }

    func previousSentence() {
        guard isActive else { return }
        slowReplayActive = false
        if currentSentenceIndex > 0 {
            jumpToSentence(currentSentenceIndex - 1)
        } else {
            Task { await advanceChapter(delta: -1) }
        }
    }

    func jumpToSentence(_ index: Int) {
        guard isActive, !sentencesSnapshot.isEmpty else { return }
        let clamped = min(max(0, index), sentencesSnapshot.count - 1)
        generation &+= 1
        let gen = generation
        slowReplayActive = false
        stopCurrentAudioOnly()
        currentSentenceIndex = clamped
        spokenCount = 0
        isPlaying = true
        updateNowPlayingInfo()
        playSentence(at: clamped, generation: gen)
    }

    /// 0.8× 慢听当前句（不改永久倍速），再次调用可恢复原速。
    func replayCurrentSentence(slow: Bool) {
        guard isActive, !sentencesSnapshot.isEmpty else { return }
        slowReplayActive = slow
        generation &+= 1
        let gen = generation
        stopCurrentAudioOnly()
        spokenCount = 0
        isPlaying = true
        playSentence(at: currentSentenceIndex, generation: gen)
    }

    func toggleSentenceLoop() {
        sentenceLoop.toggle()
    }

    func toggleSleepAtChapterEnd() {
        sleepAtChapterEnd.toggle()
        if sleepAtChapterEnd {
            cancelSleepTimer()
        }
    }

    func setSleepMinutes(_ minutes: Int?) {
        cancelSleepTimer()
        guard let minutes, minutes > 0 else {
            sleepAtChapterEnd = false
            return
        }
        sleepAtChapterEnd = false
        sleepRemainingSeconds = minutes * 60
        sleepTimerTask = Task { @MainActor [weak self] in
            while let self, let rem = self.sleepRemainingSeconds, rem > 0 {
                try? await Task.sleep(for: .seconds(1))
                if Task.isCancelled { return }
                let next = rem - 1
                self.sleepRemainingSeconds = next
                if next == 0 {
                    self.sleepRemainingSeconds = nil
                    self.pause()
                    self.statusMessage = "已到定时，听读已暂停"
                    return
                }
            }
        }
    }

    func retryCloudPlayback() {
        usingOfflineFallback = false
        fallbackReason = nil
        invalidateAudioCache()
        if isActive {
            replayFromCurrentAfterConfigChange()
        }
    }

    func jumpToChapter(_ chapterIndex: Int) {
        guard isActive, let book = activeBook, let life = boundLife else { return }
        generation &+= 1
        let gen = generation
        isBuffering = true
        chapterLoadTask?.cancel()
        chapterLoadTask = Task { @MainActor [weak self] in
            guard let self else { return }
            guard let loaded = await self.loadNonEmptyChapter(book: book, startingAt: max(0, chapterIndex), life: life, direction: 1) else {
                if gen == self.generation {
                    self.isBuffering = false
                    self.statusMessage = "该章节没有可朗读的正文"
                }
                return
            }
            guard gen == self.generation, !Task.isCancelled, self.isActive, self.activeBook?.id == book.id else { return }
            self.applyLoadedChapter(loaded, book: book, life: life)
        }
    }

    func advanceChapter(delta: Int) async {
        guard isActive, let book = activeBook, let life = boundLife else { return }
        let nextIdx = activeChapterIndex + delta
        guard nextIdx >= 0 else {
            statusMessage = "已经是第一章"
            return
        }
        if totalChapters > 0 && nextIdx >= totalChapters {
            statusMessage = "已经听完最后一章"
            pause()
            return
        }
        generation &+= 1
        let gen = generation
        isBuffering = true
        chapterLoadTask?.cancel()
        guard let loaded = await loadNonEmptyChapter(book: book, startingAt: nextIdx, life: life, direction: delta >= 0 ? 1 : -1) else {
            if gen == generation {
                isBuffering = false
                statusMessage = delta > 0 ? "后面没有更多正文了" : "前面没有更多正文了"
                if delta > 0 { pause() }
            }
            return
        }
        guard gen == generation, !Task.isCancelled, isActive, activeBook?.id == book.id else { return }
        applyLoadedChapter(loaded, book: book, life: life)
    }

    private func applyLoadedChapter(
        _ loaded: (chapterIndex: Int, title: String, sentences: [ReaderTTSSentence], totalChapters: Int),
        book: LibraryBook,
        life: ShuxiModel
    ) {
        generation &+= 1
        let gen = generation
        cancelPlaybackTasks()
        clearChapterScriptState()
        activeChapterIndex = loaded.chapterIndex
        activeChapterTitle = loaded.title
        totalChapters = max(totalChapters, loaded.totalChapters, loaded.chapterIndex + 1)
        sentencesSnapshot = loaded.sentences
        currentSentenceIndex = 0
        spokenCount = 0
        slowReplayActive = false
        isPlaying = true
        statusMessage = nil
        reportListeningProgress(chapterMoved: true)
        onProgressAdvanced?(activeChapterIndex, currentSentenceIndex)
        if multiVoice && book.id > 0 && customChapterLoader == nil {
            if customAudioProvider == nil {
                Task { @MainActor [weak self] in
                    guard let self else { return }
                    await self.awaitOpeningScript(book: book, chapterIndex: loaded.chapterIndex, sentences: loaded.sentences, life: life, generation: gen)
                    guard gen == self.generation, self.isActive, self.isPlaying else { return }
                    self.updateNowPlayingInfo()
                    self.playSentence(at: 0, generation: gen)
                }
                return
            } else {
                loadScriptInBackground(book: book, chapterIndex: loaded.chapterIndex, sentences: loaded.sentences, life: life, refresh: false)
            }
        }
        updateNowPlayingInfo()
        playSentence(at: 0, generation: gen)
    }

    func stop() {
        if isActive {
            reportListeningProgress(chapterMoved: false)
        }
        generation &+= 1
        cancelPlaybackTasks()
        cancelSleepTimer()
        clearChapterScriptState()
        isActive = false
        isPlaying = false
        isBuffering = false
        isDramaStagePresented = false
        slowReplayActive = false
        sentenceLoop = false
        sleepAtChapterEnd = false
        activeBook = nil
        activeBookArtwork = nil
        activeChapterTitle = ""
        sentencesSnapshot = []
        currentSentenceIndex = 0
        spokenCount = 0
        statusMessage = nil
        usingOfflineFallback = false
        fallbackReason = nil
        MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
    }

    // MARK: - 剧本解析与应用（可单测）

    func applyScriptEnvelope(_ env: BookTTSScriptEnvelope) {
        chapterSpeakers = env.speakers
        var map: [Int: String] = [:]
        for (k, v) in env.assignments {
            if let sid = Int(k), !v.isEmpty {
                map[sid] = v
            }
        }
        sentenceSpeakers = map
        if !env.cast.isEmpty {
            speakerCast = env.cast
        }
        var styles: [Int: String] = [:]
        for (k, v) in env.styleCaptions {
            if let sid = Int(k), !v.isEmpty { styles[sid] = v }
        }
        sentenceStyleCaptions = styles
        var irodori: [Int: String] = [:]
        for (k, v) in env.irodoriLines {
            if let sid = Int(k), !v.isEmpty { irodori[sid] = v }
        }
        sentenceIrodoriLines = irodori
    }

    private func awaitOpeningScript(
        book: LibraryBook,
        chapterIndex: Int,
        sentences: [ReaderTTSSentence],
        life: ShuxiModel,
        generation gen: Int
    ) async {
        let (ready, signal) = AsyncStream<Void>.makeStream()
        loadScriptInBackground(
            book: book,
            chapterIndex: chapterIndex,
            sentences: sentences,
            life: life,
            refresh: false,
            openingSignal: signal
        )
        let timeout = Task {
            try? await Task.sleep(for: .milliseconds(1800))
            signal.finish()
        }
        var iter = ready.makeAsyncIterator()
        _ = await iter.next()
        timeout.cancel()
        _ = gen
    }

    private func loadScriptInBackground(
        book: LibraryBook,
        chapterIndex: Int,
        sentences: [ReaderTTSSentence],
        life: ShuxiModel,
        refresh: Bool,
        openingSignal: AsyncStream<Void>.Continuation? = nil
    ) {
        scriptTask?.cancel()
        scriptLoading = true
        let lang = resolvedLanguage(for: book, text: sentences.first?.text ?? book.title)
        let model = resolvedSafeModel()
        let narrator = resolvedVoice(for: lang, model: model)
        let focusId = sentences.indices.contains(currentSentenceIndex) ? sentences[currentSentenceIndex].id : sentences.first?.id
        scriptTask = Task { @MainActor [weak self] in
            defer {
                openingSignal?.finish()
                self?.scriptLoading = false
            }
            guard let self else { return }
            // 长章节冷启动两段式分角：先快速完成首窗台本释放开播等待，再后台补全整章。
            if !refresh && sentences.count > 36 {
                if let fastEnv = await life.fetchBookTTSScript(
                    bookId: book.id,
                    chapterIndex: chapterIndex,
                    lang: lang,
                    model: model,
                    narratorVoice: narrator,
                    sentences: sentences,
                    refresh: false,
                    windowOnly: true,
                    focusStartId: focusId
                ) {
                    guard !Task.isCancelled,
                          self.activeBook?.id == book.id,
                          self.activeChapterIndex == chapterIndex else { return }
                    self.applyScriptEnvelope(fastEnv)
                    openingSignal?.finish()
                    if !fastEnv.partial {
                        return
                    }
                }
            }
            if let env = await life.fetchBookTTSScript(
                bookId: book.id,
                chapterIndex: chapterIndex,
                lang: lang,
                model: model,
                narratorVoice: narrator,
                sentences: sentences,
                refresh: refresh,
                windowOnly: false
            ) {
                guard !Task.isCancelled,
                      self.activeBook?.id == book.id,
                      self.activeChapterIndex == chapterIndex else { return }
                self.applyScriptEnvelope(env)
                // 清理后续尚未播放句子的单声线预取缓存，让多角色声线立刻接管。
                self.preparedNextPlayer = nil
                for key in Array(self.audioCache.keys) where key > self.currentSentenceIndex {
                    self.audioCache.removeValue(forKey: key)
                }
                for key in Array(self.prefetchTasks.keys) where key > self.currentSentenceIndex {
                    self.prefetchTasks[key]?.cancel()
                    self.prefetchTasks.removeValue(forKey: key)
                }
            }
        }
    }

    private func clearChapterScriptState() {
        scriptTask?.cancel()
        scriptTask = nil
        scriptLoading = false
        chapterSpeakers = []
        sentenceSpeakers = [:]
        sentenceStyleCaptions = [:]
        sentenceIrodoriLines = [:]
    }

    private func invalidateAudioCache() {
        preparedNextPlayer = nil
        for (_, t) in prefetchTasks { t.cancel() }
        prefetchTasks.removeAll()
        audioCache.removeAll()
    }

    private func replayFromCurrentAfterConfigChange() {
        generation &+= 1
        let gen = generation
        stopCurrentAudioOnly()
        spokenCount = 0
        if isPlaying {
            playSentence(at: currentSentenceIndex, generation: gen)
        }
    }

    // MARK: - 章节加载（服务端优先 -> 本机 EPUB/PDF 离线提取）

    private func loadNonEmptyChapter(
        book: LibraryBook,
        startingAt startIdx: Int,
        life: ShuxiModel,
        direction: Int = 1
    ) async -> (chapterIndex: Int, title: String, sentences: [ReaderTTSSentence], totalChapters: Int)? {
        var idx = max(0, startIdx)
        for _ in 0..<24 {
            if let custom = customChapterLoader {
                if let res = await custom(book, idx), !res.sentences.isEmpty {
                    return (idx, res.title, res.sentences, res.totalChapters)
                }
                idx += direction
                if idx < 0 { break }
                continue
            }

            if let loaded = await loadSingleChapter(book: book, chapterIndex: idx, life: life) {
                if !loaded.sentences.isEmpty {
                    return (idx, loaded.title, loaded.sentences, loaded.totalChapters)
                }
                if direction > 0, loaded.totalChapters > 0, idx + 1 >= loaded.totalChapters { break }
                if direction < 0, idx == 0 { break }
                idx += direction
                continue
            }
            break
        }
        return nil
    }

    private func loadSingleChapter(
        book: LibraryBook,
        chapterIndex: Int,
        life: ShuxiModel
    ) async -> (title: String, sentences: [ReaderTTSSentence], totalChapters: Int)? {
        if book.id > 0, !book.isPDFFile, let client = life.client {
            if let env = try? await client.get(
                "api/books/\(book.id)/tts/chapter?chapter=\(max(0, chapterIndex))",
                as: BookTTSChapterEnvelope.self,
                owner: true
            ) {
                let sents = env.sentences.map {
                    ReaderTTSSentence(
                        id: $0.id, pIdx: $0.pIdx, start: $0.start, end: $0.end,
                        text: $0.text, spokenText: $0.spokenText, isDialogue: $0.isDialogue, visible: true
                    )
                }
                let title = env.chapterTitle.isEmpty ? "第 \(chapterIndex + 1) 章" : env.chapterTitle
                return (title, sents, env.totalChapters)
            }
        }

        if book.isPDFFile {
            let localURL = life.books.local.localURL(for: book.id, ext: book.readerExt)
            if FileManager.default.fileExists(atPath: localURL.path),
               let doc = PDFDocument(url: localURL), doc.pageCount > 0,
               chapterIndex >= 0, chapterIndex < doc.pageCount,
               let pg = doc.page(at: chapterIndex) {
                let raw = (pg.string ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let parts = Self.splitSentences(raw)
                var offset = 0
                let list = parts.enumerated().map { i, part -> ReaderTTSSentence in
                    let s = ReaderTTSSentence(id: i, pIdx: i, start: offset, end: offset + part.count, text: part, spokenText: part, visible: true)
                    offset += part.count
                    return s
                }
                return ("第 \(chapterIndex + 1) 页", list, doc.pageCount)
            }
            return nil
        }

        let localURL = life.books.local.localURL(for: book.id, ext: book.readerExt)
        if FileManager.default.fileExists(atPath: localURL.path),
           let archive = BookEpubStreamArchive.open(fileURL: localURL),
           let parsed = archive.extractChapterSentences(chapterIndex: chapterIndex) {
            let title = parsed.title.isEmpty ? "第 \(chapterIndex + 1) 章" : parsed.title
            return (title, parsed.sentences, parsed.totalChapters)
        }
        return nil
    }

    // MARK: - 播放与预取管线

    private func playSentence(at index: Int, generation gen: Int) {
        guard gen == generation, isActive, isPlaying,
              let book = activeBook, index >= 0, index < sentencesSnapshot.count else { return }

        currentSentenceIndex = index
        spokenCount = 0
        let sentence = sentencesSnapshot[index]
        let lang = resolvedLanguage(for: book, text: sentence.text)
        let model = resolvedSafeModel()
        let voice = resolvedVoiceForSentence(sentence, lang: lang, model: model)
        updateNowPlayingInfo()

        // 预取接下来 3 句（Irodori 串行预取 1 句），并为紧邻下一句提前预解码 AVAudioPlayer，消除句间顿挫。
        let prefetchWindow = (model == "irodori-v5") ? 1 : 3
        for step in 1...prefetchWindow where index + step < sentencesSnapshot.count {
            let nextSent = sentencesSnapshot[index + step]
            let nextLang = resolvedLanguage(for: book, text: nextSent.text)
            let nextVoice = resolvedVoiceForSentence(nextSent, lang: nextLang, model: model)
            prefetchSentence(at: index + step, book: book, lang: nextLang, model: model, voice: nextVoice, generation: gen)
        }

        // 若下一句已预解码完成，零延迟无缝接播，避免句间停顿。
        if let prepped = preparedNextPlayer, prepped.index == index {
            preparedNextPlayer = nil
            let player = prepped.player
            player.delegate = self
            player.enableRate = true
            player.rate = Float(effectiveRate)
            audioPlayer = player
            isBuffering = false
            usingOfflineFallback = false
            fallbackReason = nil
            if player.play() {
                startSpokenTicker(sentence: sentence, duration: player.duration)
                onProgressAdvanced?(activeChapterIndex, index)
                updateNowPlayingInfo()
                return
            }
        }

        playbackTask?.cancel()
        playbackTask = Task { @MainActor [weak self] in
            guard let self else { return }
            self.isBuffering = true
            let audioData = await self.fetchAudioData(index: index, book: book, sentence: sentence, lang: lang, model: model, voice: voice)
            guard gen == self.generation, !Task.isCancelled, self.isActive, self.isPlaying else {
                self.isBuffering = false
                return
            }
            self.isBuffering = false

            if let data = audioData, !data.isEmpty {
                do {
                    let player = try AVAudioPlayer(data: data)
                    player.delegate = self
                    player.enableRate = true
                    player.rate = Float(self.effectiveRate)
                    player.prepareToPlay()
                    self.audioPlayer = player
                    self.usingOfflineFallback = false
                    self.fallbackReason = nil
                    if player.play() {
                        self.startSpokenTicker(sentence: sentence, duration: player.duration)
                        self.onProgressAdvanced?(self.activeChapterIndex, index)
                        self.updateNowPlayingInfo()
                        // 如果紧邻下一句音频已经在内存缓存中，立即预解码 AVAudioPlayer 待命。
                        if let nextData = self.audioCache[index + 1] {
                            self.warmUpNextPlayer(index: index + 1, data: nextData, generation: gen)
                        }
                        return
                    }
                } catch {
                    // 音频解码失败则回退系统语音，不让整条听读卡死。
                }
            }

            // 纯离线或网络不可用兜底：系统 AVSpeechSynthesizer（不产生任何费用）
            self.usingOfflineFallback = true
            self.fallbackReason = self.boundLife?.client == nil ? "离线模式，使用系统音色" : "云端音色暂不可用，已切系统音色"
            self.speakWithSystemSynthesizer(sentence: sentence, lang: lang)
            self.onProgressAdvanced?(self.activeChapterIndex, index)
        }
    }

    private func warmUpNextPlayer(index: Int, data: Data, generation gen: Int) {
        guard gen == generation, index == currentSentenceIndex + 1, preparedNextPlayer?.index != index else { return }
        if let player = try? AVAudioPlayer(data: data) {
            player.enableRate = true
            player.rate = Float(effectiveRate)
            player.prepareToPlay()
            preparedNextPlayer = (index: index, player: player)
        }
    }

    private func prefetchSentence(at index: Int, book: LibraryBook, lang: String, model: String, voice: String, generation gen: Int) {
        if let cached = audioCache[index] {
            if index == currentSentenceIndex + 1 {
                warmUpNextPlayer(index: index, data: cached, generation: gen)
            }
            return
        }
        guard prefetchTasks[index] == nil, index < sentencesSnapshot.count else { return }
        let sentence = sentencesSnapshot[index]
        let chapter = activeChapterIndex
        let diskKey = diskAudioCacheKey(bookId: book.id, chapterIndex: chapter, sentence: sentence, lang: lang, model: model, voice: voice)
        let cache = diskCache
        prefetchTasks[index] = Task { @MainActor [weak self] in
            guard let self, gen == self.generation else { return nil }
            if let hit = await Task.detached(priority: .utility, operation: { cache.load(forKey: diskKey) }).value {
                if gen == self.generation {
                    self.storeAudioCache(hit, for: index)
                    if index == self.currentSentenceIndex + 1 {
                        self.warmUpNextPlayer(index: index, data: hit, generation: gen)
                    }
                }
                return hit
            }
            let data = await self.synthesizeAudio(bookId: book.id, sentence: sentence, lang: lang, model: model, voice: voice)
            if let data {
                await Task.detached(priority: .utility) { cache.store(data, forKey: diskKey) }.value
                if gen == self.generation {
                    self.storeAudioCache(data, for: index)
                    if index == self.currentSentenceIndex + 1 {
                        self.warmUpNextPlayer(index: index, data: data, generation: gen)
                    }
                }
            }
            return data
        }
    }

    private func fetchAudioData(
        index: Int,
        book: LibraryBook,
        sentence: ReaderTTSSentence,
        lang: String,
        model: String,
        voice: String
    ) async -> Data? {
        if let cached = audioCache[index] { return cached }
        if let inflight = prefetchTasks[index] {
            let data = await inflight.value
            prefetchTasks[index] = nil
            if let data { return data }
        }
        let diskKey = diskAudioCacheKey(bookId: book.id, chapterIndex: activeChapterIndex, sentence: sentence, lang: lang, model: model, voice: voice)
        let cache = diskCache
        if let diskHit = await Task.detached(priority: .userInitiated, operation: { cache.load(forKey: diskKey) }).value {
            storeAudioCache(diskHit, for: index)
            return diskHit
        }
        let data = await synthesizeAudio(bookId: book.id, sentence: sentence, lang: lang, model: model, voice: voice)
        if let data {
            storeAudioCache(data, for: index)
            await Task.detached(priority: .utility) { cache.store(data, forKey: diskKey) }.value
        }
        return data
    }

    func diskAudioCacheKey(
        bookId: Int,
        chapterIndex: Int,
        sentence: ReaderTTSSentence,
        lang: String,
        model: String,
        voice: String
    ) -> String {
        let textToSpeak: String
        if model == "irodori-v5", let line = sentenceIrodoriLines[sentence.id], !line.isEmpty {
            textToSpeak = line
        } else {
            textToSpeak = sentence.spokenText
        }
        let role = sentence.isDialogue ? "dialogue" : "narration"
        let acting = (model == "edge-neural") ? 0 : (emotionTags ? (sentence.isDialogue ? dialogueLevel : narrationLevel) : 0)
        let style = (model == "edge-neural") ? "" : (sentenceStyleCaptions[sentence.id] ?? "")
        let pronRev = boundLife?.books.ttsPronunciationRevision ?? 0
        return BookTTSDiskCache.cacheKey(
            bookId: bookId,
            chapterIndex: chapterIndex,
            model: model,
            voice: voice,
            lang: lang,
            role: role,
            actingLevel: acting,
            styleCaption: style,
            text: textToSpeak,
            pronunciationToken: "\(pronRev)-\(pronunciationEpoch)"
        )
    }

    private func storeAudioCache(_ data: Data, for index: Int) {
        audioCache[index] = data
        guard audioCache.count > Self.maxAudioCacheEntries else { return }
        let anchor = currentSentenceIndex
        let victims = audioCache.keys
            .filter { $0 != index }
            .sorted { abs($0 - anchor) > abs($1 - anchor) }
        for key in victims.prefix(audioCache.count - Self.maxAudioCacheEntries) {
            audioCache.removeValue(forKey: key)
        }
    }

    static func saveSentenceIndex(_ sentenceIndex: Int, bookId: Int, chapterIndex: Int) {
        guard bookId != 0 else { return }
        let payload = "\(chapterIndex):\(max(0, sentenceIndex))"
        UserDefaults.standard.set(payload, forKey: "\(ttsSentenceResumeKeyPrefix)\(bookId)")
    }

    static func loadSavedSentenceIndex(bookId: Int, chapterIndex: Int) -> Int? {
        guard bookId != 0,
              let raw = UserDefaults.standard.string(forKey: "\(ttsSentenceResumeKeyPrefix)\(bookId)") else { return nil }
        let parts = raw.split(separator: ":")
        guard parts.count == 2,
              let savedChapter = Int(parts[0]),
              savedChapter == chapterIndex,
              let savedSentence = Int(parts[1]),
              savedSentence >= 0 else { return nil }
        return savedSentence
    }

    private func synthesizeAudio(
        bookId: Int,
        sentence: ReaderTTSSentence,
        lang: String,
        model: String,
        voice: String
    ) async -> Data? {
        if let provider = customAudioProvider {
            return try? await provider(bookId, sentence, lang, model, voice)
        }
        guard let client = boundLife?.client, bookId > 0 else { return nil }
        let textToSpeak: String
        if model == "irodori-v5", let line = sentenceIrodoriLines[sentence.id], !line.isEmpty {
            textToSpeak = line
        } else {
            textToSpeak = sentence.spokenText
        }
        var body: [String: Any] = [
            "text": textToSpeak,
            "sentences": [textToSpeak],
            "lang": lang,
            "model": model,
        ]
        if !voice.isEmpty { body["reference_id"] = voice }
        if model != "edge-neural" {
            let role = sentence.isDialogue ? "dialogue" : "narration"
            body["role"] = role
            if emotionTags {
                body["acting_level"] = sentence.isDialogue ? dialogueLevel : narrationLevel
            } else {
                body["acting_level"] = 0
            }
            if let style = sentenceStyleCaptions[sentence.id], !style.isEmpty {
                body["style_caption"] = style
            }
        }
        let res = try? await client.postDataWithHeaders(
            "api/books/\(bookId)/tts/synthesize",
            json: body,
            owner: true,
            accept: "audio/mpeg"
        )
        return res?.data
    }

    private func speakWithSystemSynthesizer(sentence: ReaderTTSSentence, lang: String) {
        let synth = speechSynth ?? AVSpeechSynthesizer()
        synth.delegate = self
        speechSynth = synth
        let utt = AVSpeechUtterance(string: sentence.spokenText)
        activeUtterance = utt
        let locale: String
        switch lang {
        case "ja": locale = "ja-JP"
        case "zh": locale = "zh-CN"
        default: locale = "en-US"
        }
        utt.voice = AVSpeechSynthesisVoice(language: locale)
        let baseRate = AVSpeechUtteranceDefaultSpeechRate
        utt.rate = min(AVSpeechUtteranceMaximumSpeechRate, max(AVSpeechUtteranceMinimumSpeechRate, baseRate * Float(effectiveRate)))
        synth.speak(utt)
    }

    private func handleCurrentSentenceFinished() {
        stopSpokenTicker()
        if let sent = currentSentence {
            spokenCount = sent.text.count
        }
        guard isActive, isPlaying else { return }
        let gen = generation

        if sentenceLoop {
            playSentence(at: currentSentenceIndex, generation: gen)
            return
        }

        slowReplayActive = false
        let next = currentSentenceIndex + 1
        if next < sentencesSnapshot.count {
            let prevSpeaker = currentSentence.map { speakerName(for: $0) } ?? "旁白"
            let nextSpeaker = speakerName(for: sentencesSnapshot[next])
            let pauseMs = (prevSpeaker != nextSpeaker && speakerPauseMs > 0) ? speakerPauseMs : 0
            if pauseMs > 0 && customAudioProvider == nil {
                playbackTask?.cancel()
                playbackTask = Task { @MainActor [weak self] in
                    try? await Task.sleep(for: .milliseconds(pauseMs))
                    guard let self, gen == self.generation, !Task.isCancelled, self.isActive, self.isPlaying else { return }
                    self.playSentence(at: next, generation: gen)
                }
            } else {
                playSentence(at: next, generation: gen)
            }
        } else {
            if sleepAtChapterEnd {
                sleepAtChapterEnd = false
                pause()
                statusMessage = "本章已读完，听读已停止"
                return
            }
            Task { @MainActor [weak self] in
                await self?.advanceChapter(delta: 1)
            }
        }
    }

    // MARK: - 逐字染色节拍器

    private func startSpokenTicker(sentence: ReaderTTSSentence?, duration: TimeInterval) {
        stopSpokenTicker()
        guard let sentence, !sentence.text.isEmpty, duration > 0.05 else { return }
        let totalChars = sentence.text.count
        spokenTickerTask = Task { @MainActor [weak self] in
            while let self, !Task.isCancelled, self.isPlaying, let player = self.audioPlayer {
                let progress = min(1.0, max(0.0, player.currentTime / max(0.05, player.duration)))
                let nextCount = Int((progress * Double(totalChars)).rounded(.up))
                if nextCount != self.spokenCount {
                    self.spokenCount = min(totalChars, nextCount)
                }
                try? await Task.sleep(for: .milliseconds(60))
            }
        }
    }

    private func stopSpokenTicker() {
        spokenTickerTask?.cancel()
        spokenTickerTask = nil
    }

    private func cancelSleepTimer() {
        sleepTimerTask?.cancel()
        sleepTimerTask = nil
        sleepRemainingSeconds = nil
    }

    // MARK: - 声线与模型安全选择（仅限免费/已授权模型）

    func resolvedSafeModel() -> String {
        let allowed: Set<String> = ["edge-neural", "s3-pro-free", "s2.1-pro-free", "irodori-v5"]
        if allowed.contains(selectedModel) { return selectedModel }
        return "edge-neural"
    }

    private func resolvedLanguage(for book: LibraryBook, text: String) -> String {
        if text.range(of: #"[\u3040-\u30ff]"#, options: .regularExpression) != nil { return "ja" }
        let hint = book.language.lowercased()
        if hint.hasPrefix("ja") { return "ja" }
        if hint.hasPrefix("zh") { return "zh" }
        if text.range(of: #"[\u4e00-\u9fff]"#, options: .regularExpression) != nil { return "zh" }
        return "en"
    }

    private func resolvedVoice(for lang: String, model: String) -> String {
        if !selectedVoice.isEmpty { return selectedVoice }
        if model == "edge-neural" {
            switch lang {
            case "ja": return "ja-JP-NanamiNeural"
            case "zh": return "zh-CN-XiaoxiaoNeural"
            default: return "en-US-AvaMultilingualNeural"
            }
        }
        let defaults = boundLife?.books.ttsDefaults
        switch lang {
        case "ja": return defaults?.ja.voice ?? ""
        case "zh": return defaults?.zh.voice ?? ""
        default: return defaults?.en.voice ?? ""
        }
    }

    // MARK: - 进度上报与系统媒体控制

    /// 结合当前章节序号与章内句进度计算全书阅读进度，避免刚进末章就被算成 99%。
    static func listeningFraction(chapterIndex: Int, totalChapters: Int, sentenceIndex: Int, sentenceCount: Int) -> Double {
        let total = max(1, totalChapters)
        let clampedChapter = max(0, min(chapterIndex, total - 1))
        let inChapter = sentenceCount > 0 ? Double(max(0, min(sentenceIndex, sentenceCount))) / Double(sentenceCount) : 0
        let raw = (Double(clampedChapter) + inChapter) / Double(total)
        return min(0.995, max(0.005, raw))
    }

    private func reportListeningProgress(chapterMoved: Bool) {
        guard let book = activeBook else { return }
        Self.saveSentenceIndex(currentSentenceIndex, bookId: book.id, chapterIndex: activeChapterIndex)
        guard book.id > 0, let life = boundLife else { return }
        let now = Date()
        let elapsed = min(600, max(0, now.timeIntervalSince(startedListeningAt)))
        startedListeningAt = now
        let frac = Self.listeningFraction(
            chapterIndex: activeChapterIndex,
            totalChapters: totalChapters,
            sentenceIndex: currentSentenceIndex,
            sentenceCount: sentencesSnapshot.count
        )
        _ = life.reportBookProgress(PendingBookProgress(
            bookId: book.id,
            cfi: "", // 保留同章精确页 CFI；跨章时服务端按 chapter_index 推进到新章首。
            fraction: frac,
            chapterTitle: activeChapterTitle,
            chapterIndex: activeChapterIndex,
            pendingSeconds: elapsed,
            prefs: nil,
            updatedAt: now,
            client: "mac"
        ))
        _ = chapterMoved
    }

    private func cancelPlaybackTasks() {
        playbackTask?.cancel()
        playbackTask = nil
        stopSpokenTicker()
        invalidateAudioCache()
        stopCurrentAudioOnly()
    }

    private func stopCurrentAudioOnly() {
        stopSpokenTicker()
        preparedNextPlayer = nil
        audioPlayer?.delegate = nil
        audioPlayer?.stop()
        audioPlayer = nil
        if let synth = speechSynth {
            synth.delegate = nil
            synth.stopSpeaking(at: .immediate)
        }
        activeUtterance = nil
    }

    private func registerRemoteCommandsIfNeeded() {
        guard !commandsRegistered else { return }
        commandsRegistered = true
        let cc = MPRemoteCommandCenter.shared()
        cc.playCommand.isEnabled = true
        cc.playCommand.addTarget { [weak self] _ in
            Task { @MainActor in self?.resume() }
            return .success
        }
        cc.pauseCommand.isEnabled = true
        cc.pauseCommand.addTarget { [weak self] _ in
            Task { @MainActor in self?.pause() }
            return .success
        }
        cc.togglePlayPauseCommand.isEnabled = true
        cc.togglePlayPauseCommand.addTarget { [weak self] _ in
            Task { @MainActor in self?.togglePlayPause() }
            return .success
        }
        cc.nextTrackCommand.isEnabled = true
        cc.nextTrackCommand.addTarget { [weak self] _ in
            Task { @MainActor in self?.nextSentence() }
            return .success
        }
        cc.previousTrackCommand.isEnabled = true
        cc.previousTrackCommand.addTarget { [weak self] _ in
            Task { @MainActor in self?.previousSentence() }
            return .success
        }
    }

    private func updateNowPlayingInfo() {
        guard isActive, let book = activeBook else {
            MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
            return
        }
        var info: [String: Any] = [
            MPMediaItemPropertyTitle: book.displayTitle,
            MPMediaItemPropertyAlbumTitle: activeChapterTitle,
            MPMediaItemPropertyArtist: book.authors.isEmpty ? "书箱听读" : book.authors,
            MPNowPlayingInfoPropertyPlaybackRate: isPlaying ? effectiveRate : 0.0,
        ]
        if let player = audioPlayer {
            info[MPMediaItemPropertyPlaybackDuration] = player.duration
            info[MPNowPlayingInfoPropertyElapsedPlaybackTime] = player.currentTime
        }
        MPNowPlayingInfoCenter.default().nowPlayingInfo = info
    }

    private static func splitSentences(_ raw: String) -> [String] {
        guard !raw.isEmpty else { return [] }
        let pattern = #"(?<=[。！？!?])|(?<=\.)\s+|\n+"#
        guard let re = try? NSRegularExpression(pattern: pattern) else { return [raw] }
        let ns = raw as NSString
        var out: [String] = []
        var pos = 0
        for m in re.matches(in: raw, range: NSRange(location: 0, length: ns.length)) {
            let end = max(pos, m.range.location)
            let chunk = ns.substring(with: NSRange(location: pos, length: end - pos))
                .replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if !chunk.isEmpty { out.append(chunk) }
            pos = NSMaxRange(m.range)
        }
        if pos < ns.length {
            let tail = ns.substring(from: pos)
                .replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if !tail.isEmpty { out.append(tail) }
        }
        return out
    }
}

extension BookTTSPlayer: AVAudioPlayerDelegate {
    nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        Task { @MainActor [weak self] in
            guard let self, self.audioPlayer === player else { return }
            self.audioPlayer = nil
            self.handleCurrentSentenceFinished()
        }
    }
}

extension BookTTSPlayer: AVSpeechSynthesizerDelegate {
    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, willSpeakRangeOfSpeechString characterRange: NSRange, utterance: AVSpeechUtterance) {
        let endIdx = characterRange.location + characterRange.length
        Task { @MainActor [weak self] in
            guard let self, self.speechSynth === synthesizer else { return }
            if let sent = self.currentSentence {
                self.spokenCount = min(sent.text.count, max(self.spokenCount, endIdx))
            }
        }
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        Task { @MainActor [weak self] in
            guard let self, self.speechSynth === synthesizer, self.activeUtterance === utterance else { return }
            self.activeUtterance = nil
            self.handleCurrentSentenceFinished()
        }
    }
}
