import AVFoundation
import CryptoKit
import Foundation
import MediaPlayer
import UIKit

enum TTSVoiceRole: String, Equatable, Sendable {
    case narration
    case dialogue
}

struct TTSPlaybackChunk: Equatable, Sendable {
    var sentences: [ReaderTTSSentence]
    var startSentenceIndex: Int
    var role: TTSVoiceRole
    var speakerName: String = "旁白"
    var voiceOverride: String? = nil
    var joinedText: String
    var styleCaption: String = ""
    var actingLevel: Int = 2
    var continuationText: String = ""
}

struct TTSSentenceTiming: Codable, Equatable, Sendable {
    var startMs: Int
    var endMs: Int
}

struct TTSFetchedChunk: Sendable {
    var data: Data
    var timings: [TTSSentenceTiming]
}

/// 箱庭全局多角色听书播放器（Fish Audio 多角色轻广播剧 + 微软极稳播音 + 锁屏跨章连播 + 防抢屏段落精控）。
/// 整段合并合成消除逐句情绪跳变，支持单章无剧透智能分角、原书振假名读音、歌词式台本跳转与跨页面后台听书。
@Observable
@MainActor
final class BookTTSPlayer: NSObject {
    var isActive = false
    var isPlaying = false
    var isBuffering = false
    var currentIndex = 0
    var totalSentences = 0
    var currentText = ""
    var currentRole: TTSVoiceRole = .narration
    var currentSpeaker = "旁白"
    var rate: Double = 1.0
    var model: String = "s3-pro-free"
    var voiceId: String = ""
    var dualVoice: Bool = true
    var multiVoice: Bool = true
    var dialogueVoiceId: String = ""
    var emotionTags: Bool = true
    var narrationLevel = 2
    var dialogueLevel = 3
    var speakerPauseMs = 120
    private(set) var sentenceLoop = false

    func toggleSentenceLoop() {
        sentenceLoop.toggle()
        if sentenceLoop { sleepAtChapterEnd = false }
    }

    var sleepAtChapterEnd = false
    var sleepRemainingSeconds: Int? = nil
    var usingOfflineFallback = false
    var fallbackReason: String? = nil
    var errorMessage: String? = nil

    // 多角色剧本、情绪指令、离线预缓存与全局后台状态
    var activeBook: LibraryBook? = nil
    var activeBookArtwork: UIImage? = nil
    var activeChapterIndex = 0
    var activeChapterTitle = ""
    var activeBookLang = "ja"
    var activeBookIsJapanese = true
    var chapterSpeakers: [BookTTSSpeakerInfo] = []
    var speakerCast: [String: String] = [:]
    var sentenceSpeakers: [Int: String] = [:]
    var sentenceEmotions: [Int: String] = [:]
    var sentenceIrodoriLines: [Int: String] = [:]
    var sentenceStyles: [Int: String] = [:]
    var scriptLoading = false
    var scriptMode = ""
    // A chapter changes rarely. Scrubbing and follow-along only read the current slot.
    private var paragraphNumbers: [Int] = []
    private var remainingCharacters: [Int] = []
    var sentencesSnapshot: [ReaderTTSSentence] = [] {
        didSet {
            var ordinals: [Int: Int] = [:]
            paragraphNumbers = sentencesSnapshot.map { sentence in
                if let n = ordinals[sentence.pIdx] { return n }
                let next = ordinals.count + 1
                ordinals[sentence.pIdx] = next
                return next
            }
            totalParagraphs = ordinals.count
            var remaining = 0
            remainingCharacters = sentencesSnapshot.reversed().map {
                remaining += $0.spokenText.count
                return remaining
            }.reversed()
        }
    }
    var userTurnedAway = false
    var slowReplayActive = false
    var precaching = false
    var precacheProgressText = ""
    var precacheFraction: Double = 0
    var prepareStatus: BookTTSPrepareStatus? = nil

    var isEdgeEngine: Bool { model == "edge-neural" }
    var isBookJapanese: Bool {
        if let activeBook {
            return activeBookIsJapanese || activeBook.language.lowercased().hasPrefix("ja")
        }
        return session?.isJapaneseBook ?? true
    }

    var currentBookLangCode: String {
        if activeBook != nil { return activeBookLang }
        if let session { return Self.inferLangCode(session: session) }
        return "ja"
    }

    var currentSentence: ReaderTTSSentence? {
        sentencesSnapshot.indices.contains(currentIndex) ? sentencesSnapshot[currentIndex] : nil
    }

    private(set) var totalParagraphs = 0

    var currentParagraphOrdinal: Int {
        guard !paragraphNumbers.isEmpty else { return 0 }
        return paragraphNumbers[min(max(0, currentIndex), paragraphNumbers.count - 1)]
    }

    var canGoPrevChapter: Bool { isActive && activeChapterIndex > 0 }
    var canGoNextChapter: Bool { isActive && (activeTotalChapters <= 0 || activeChapterIndex + 1 < activeTotalChapters) }
    var bookFraction: Double {
        if let session, session.book.id == activeBook?.id {
            return session.fraction
        }
        return estimatedBookFraction()
    }

    var estimatedRemainingMinutes: Int {
        guard !remainingCharacters.isEmpty else { return 0 }
        let chars = remainingCharacters[min(max(0, currentIndex), remainingCharacters.count - 1)]
        guard chars > 0 else { return 0 }
        let charsPerMin = (isBookJapanese ? 310.0 : 280.0) * max(0.5, rate)
        return max(1, Int(ceil(Double(chars) / charsPerMin)))
    }

    func speakerName(for sentence: ReaderTTSSentence) -> String {
        if let sp = sentenceSpeakers[sentence.id], !sp.isEmpty { return sp }
        if sentence.isDialogue { return "角色" }
        return "旁白"
    }

    func isPlayingBook(_ bookId: Int) -> Bool {
        isActive && activeBook?.id == bookId
    }

    @ObservationIgnored private var sentences: [ReaderTTSSentence] = []
    @ObservationIgnored private var chunks: [TTSPlaybackChunk] = []
    @ObservationIgnored private var currentChunkIndex = 0
    @ObservationIgnored private var activeChunkTimings: [TTSSentenceTiming] = []
    @ObservationIgnored private var activeSentenceOffset = 0
    @ObservationIgnored private var offlineSentenceIdx = 0
    @ObservationIgnored private var slowReplayTargetIndex: Int? = nil
    @ObservationIgnored private var lastSpokenSpeaker = "旁白"
    @ObservationIgnored private weak var session: BookReaderSession?
    @ObservationIgnored private weak var life: ShuxiModel?
    @ObservationIgnored private var audioPlayer: AVAudioPlayer?
    @ObservationIgnored private var fallbackSynth: AVSpeechSynthesizer?
    @ObservationIgnored private var activeOfflineUtterance: AVSpeechUtterance?
    @ObservationIgnored private var sessionGeneration: UInt64 = 0
    @ObservationIgnored private var chapterSwitchTask: Task<Void, Never>?
    @ObservationIgnored private var playTask: Task<Void, Never>?
    @ObservationIgnored private var progressTask: Task<Void, Never>?
    @ObservationIgnored private var scriptTask: Task<Void, Never>?
    @ObservationIgnored private var preparePollTask: Task<Void, Never>?
    @ObservationIgnored private var prefetchTasks: [String: Task<TTSFetchedChunk?, Never>] = [:]
    @ObservationIgnored private var inFlightPrefetchKeys: Set<String> = []
    @ObservationIgnored private var preparedNextCacheKey: String? = nil
    @ObservationIgnored private var preparedNextPlayer: AVAudioPlayer? = nil
    @ObservationIgnored private var preparedNextTimings: [TTSSentenceTiming] = []
    @ObservationIgnored private var prefetchedNextChapterKey: String? = nil
    @ObservationIgnored private var precacheTask: Task<Void, Never>? = nil
    @ObservationIgnored private var bgListeningLastTick: Date? = nil
    @ObservationIgnored private var bgListeningAccumulated: Double = 0
    private(set) var activeTotalChapters: Int = 0
    @ObservationIgnored private var lastLiveIslandSyncAt: Date = .distantPast
    @ObservationIgnored private var sleepTimerTask: Task<Void, Never>?
    @ObservationIgnored private var remoteConfigured = false
    @ObservationIgnored private var interruptionObserver: NSObjectProtocol?
    @ObservationIgnored private var routeObserver: NSObjectProtocol?
    @ObservationIgnored private var backgroundObserver: NSObjectProtocol?
    @ObservationIgnored private var foregroundObserver: NSObjectProtocol?

    private var openingScriptID: UUID?
    @ObservationIgnored private var activePronDigest: String = ""

    nonisolated static let rates: [Double] = [0.75, 0.8, 0.9, 1.0, 1.1, 1.15, 1.25, 1.5, 1.75, 2.0]

    func syncChapterTitleFromReader(_ readerTitle: String) {
        let clean = normalizeBookChapterTitle(readerTitle)
        guard isActive, !clean.isEmpty, clean != activeChapterTitle else { return }
        activeChapterTitle = clean
        updateNowPlaying()
        syncLiveActivity(force: true)
    }

    nonisolated static func refineChapterTitle(
        current: String,
        book: LibraryBook,
        chapterIndex: Int,
        localStore: BookLocalStore?
    ) -> String {
        guard !book.isPDFFile, let localStore,
              localStore.isDownloaded(bookId: book.id, ext: book.readerExt),
              let tocTitle = BookEpubStreamArchive.open(fileURL: localStore.localURL(for: book.id, ext: book.readerExt))?.chapterTitle(forSpineIndex: chapterIndex),
              !tocTitle.isEmpty else {
            return current
        }
        return normalizeBookChapterTitle(tocTitle)
    }

    nonisolated static func usesIrodori(model: String, voiceId: String) -> Bool {
        model == "irodori-v5" || voiceId.hasPrefix("irodori:")
    }

    nonisolated static func isMeaningfulChapterBanner(_ raw: String) -> Bool {
        let t = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty, t != "表紙", t != "本編", t != "目次" else { return false }
        if t.hasPrefix("第"), t.hasSuffix("节") || t.hasSuffix("節") {
            let mid = t.dropFirst().dropLast().trimmingCharacters(in: .whitespaces)
            if Int(mid) != nil { return false }
        }
        return true
    }

    nonisolated static func resolveSkippedChapterTitle(
        returnedTitle: String,
        firstSentence: String,
        bannerTitle: String?,
        chapterIndex: Int
    ) -> String {
        let clean = normalizeBookChapterTitle(returnedTitle)
        let first = firstSentence.trimmingCharacters(in: .whitespacesAndNewlines)
        let looksLikeSentenceLead = !clean.isEmpty && !first.isEmpty
            && (first.hasPrefix(clean.prefix(min(12, clean.count))) || clean.hasPrefix(first.prefix(min(12, first.count))))
        if let bannerTitle, !bannerTitle.isEmpty, clean.isEmpty || looksLikeSentenceLead {
            return bannerTitle
        }
        if looksLikeSentenceLead && clean.count > 22 {
            return "第 \(chapterIndex + 1) 节"
        }
        return clean.isEmpty ? "第 \(chapterIndex + 1) 节" : clean
    }

    nonisolated static func pronunciationDigest(rules: [BookTTSPronunciationRule], bookId: Int) -> String {
        let relevant = rules
            .filter { $0.scope == "global" || $0.bookId == nil || $0.bookId == bookId }
            .sorted { ($0.scope, $0.lang, $0.source, $0.reading) < ($1.scope, $1.lang, $1.source, $1.reading) }
        guard !relevant.isEmpty else { return "0" }
        let raw = relevant.map { "\($0.lang):\($0.source)=\($0.reading)" }.joined(separator: "|")
        let d = SHA256.hash(data: Data(raw.utf8))
        return d.prefix(4).map { String(format: "%02x", $0) }.joined()
    }

    private static func inferLangCode(session: BookReaderSession) -> String {
        if session.isJapaneseBook { return "ja" }
        let raw = (session.enhancement?.language.isEmpty == false ? session.enhancement!.language : session.book.language).lowercased()
        if raw.hasPrefix("en") { return "en" }
        if raw.hasPrefix("ja") || raw.contains("jp") { return "ja" }
        return "zh"
    }

    func attach(session: BookReaderSession, life: ShuxiModel) {
        self.session = session
        self.life = life
        if isActive && activeBook?.id == session.book.id {
            activeBook = session.book
            if session.phase == .ready {
                syncReaderToActivePlaybackIfNeeded(followActiveChapter: session.followPlayback)
            }
            return
        }
        guard !isActive else { return }
        applyPrefsOrDefaults(from: session, life: life)
    }

    func detachSession(_ closingSession: BookReaderSession) {
        if session === closingSession {
            session = nil
            if isActive {
                bgListeningLastTick = isPlaying ? Date() : nil
                syncLiveActivity(force: true)
            }
        }
    }

    /// 书架只在当前页标出朗读句。用户主动返回朗读处时才跨章、滚动。
    func syncReaderToActivePlaybackIfNeeded(followActiveChapter: Bool) {
        guard isActive, let session, activeBook?.id == session.book.id, session.phase == .ready else { return }
        userTurnedAway = !followActiveChapter
        guard followActiveChapter || (isPlaying && session.currentChapterIndex == activeChapterIndex) else { return }
        let chapter = activeChapterIndex
        Task { @MainActor [weak self, weak session] in
            guard let self, let session, session === self.session, self.isActive,
                  session.book.id == self.activeBook?.id, chapter == self.activeChapterIndex else { return }
            if session.currentChapterIndex != chapter {
                guard followActiveChapter, !self.userTurnedAway,
                      await session.controller.goToChapterIndex(chapter),
                      self.isActive, session === self.session, chapter == self.activeChapterIndex else { return }
                session.currentChapterIndex = chapter
            }
            let visible = await session.controller.getChapterSentences()
            guard self.isActive, session === self.session, session.book.id == self.activeBook?.id,
                  chapter == self.activeChapterIndex, session.currentChapterIndex == chapter,
                  self.sentences.indices.contains(self.currentIndex) else { return }
            let id = self.sentences[self.currentIndex].id
            if !followActiveChapter, visible.contains(where: { $0.id == id && $0.visible }) {
                self.userTurnedAway = false
            }
            session.controller.highlightTtsSentence(id, autoTurn: followActiveChapter && !self.userTurnedAway)
        }
    }

    func refreshPrefsFromSessionIfNeeded(session: BookReaderSession) {
        guard let life else { return }
        if !isActive {
            applyPrefsOrDefaults(from: session, life: life)
            return
        }
        guard activeBook?.id == session.book.id else { return }
        if session.prefs.ttsModel != model || session.prefs.ttsVoice != voiceId {
            model = session.prefs.ttsModel
            voiceId = session.prefs.ttsVoice
            dialogueVoiceId = session.prefs.ttsDialogueVoice
            dualVoice = session.prefs.ttsDualVoice
            multiVoice = session.prefs.ttsMultiVoice
            emotionTags = session.prefs.ttsEmotionTags
        }
    }

    private func applyPrefsOrDefaults(from session: BookReaderSession, life: ShuxiModel) {
        applyHeadlessPrefsOrDefaults(
            bookLang: session.enhancement?.language.isEmpty == false ? session.enhancement!.language : session.book.language,
            isJapanese: session.isJapaneseBook,
            prefs: session.prefs,
            life: life
        )
    }

    func applyHeadlessPrefsOrDefaults(
        bookLang rawLang: String,
        isJapanese: Bool,
        prefs: BookPrefs,
        life: ShuxiModel
    ) {
        let lang: String = {
            if isJapanese { return "ja" }
            let raw = rawLang.lowercased()
            if raw.hasPrefix("en") { return "en" }
            if raw.hasPrefix("ja") || raw.contains("jp") { return "ja" }
            return "zh"
        }()
        activeBookLang = lang
        activeBookIsJapanese = isJapanese
        narrationLevel = prefs.ttsNarration
        dialogueLevel = prefs.ttsDialogue
        speakerPauseMs = prefs.ttsPauseMs
        let profile = life.books.ttsDefaults.profile(for: lang)
        let unconfiguredBook = prefs.ttsVoice.isEmpty && prefs.ttsModel == "s3-pro-free"
        if unconfiguredBook && profile.isConfigured {
            model = profile.model.isEmpty ? "s3-pro-free" : profile.model
            voiceId = profile.voice
            rate = min(max(profile.rate, 0.75), 2.0)
            dualVoice = profile.dualVoice
            multiVoice = profile.multiVoice
            dialogueVoiceId = profile.dialogueVoice
            emotionTags = prefs.ttsEmotionTags && profile.emotionTags
        } else {
            rate = min(max(prefs.ttsRate, 0.75), 2.0)
            model = prefs.ttsModel
            voiceId = prefs.ttsVoice
            dualVoice = prefs.ttsDualVoice
            multiVoice = prefs.ttsMultiVoice
            dialogueVoiceId = prefs.ttsDialogueVoice
            emotionTags = prefs.ttsEmotionTags
        }
    }

    func start(startingAtSentenceId: Int? = nil) async {
        guard let session, let life else { return }
        let switchingBooks = isActive && activeBook?.id != session.book.id
        if switchingBooks {
            stop()
        } else if isActive {
            cancelPrefetches()
            stopCurrentPlaybackOnly()
        }
        applyPrefsOrDefaults(from: session, life: life)
        activeBook = session.book
        activeChapterIndex = session.currentChapterIndex
        activeChapterTitle = session.displayChapter
        activeBookLang = Self.inferLangCode(session: session)
        activeBookIsJapanese = session.isJapaneseBook
        activePronDigest = Self.pronunciationDigest(rules: life.books.ttsPronunciations, bookId: session.book.id)

        errorMessage = nil
        fallbackReason = nil
        usingOfflineFallback = false
        userTurnedAway = false
        slowReplayActive = false
        sessionGeneration &+= 1
        let gen = sessionGeneration
        chapterSwitchTask?.cancel()
        chapterSwitchTask = nil
        activeOfflineUtterance = nil
        slowReplayTargetIndex = nil
        isActive = true
        isBuffering = true
        configureAudioSession()
        configureRemoteCommands()
        activeBookArtwork = await life.bookCover(session.book)
        guard gen == sessionGeneration, isActive else { return }

        var list = await session.controller.getChapterSentences()
        guard gen == sessionGeneration, isActive else { return }
        if list.isEmpty {
            // 若当前停在封面或纯插图页，自动向后顺延寻找首个正文章节。
            for _ in 0..<14 {
                guard await session.controller.nextChapter(), gen == sessionGeneration, isActive else { break }
                try? await Task.sleep(for: .milliseconds(280))
                guard gen == sessionGeneration, isActive else { return }
                let nextList = await session.controller.getChapterSentences()
                if !nextList.isEmpty {
                    list = nextList
                    activeChapterIndex = session.currentChapterIndex
                    activeChapterTitle = session.displayChapter
                    break
                }
            }
        }
        guard gen == sessionGeneration, isActive else { return }
        guard !list.isEmpty else {
            cancelPrefetches()
            stopCurrentPlaybackOnly()
            isPlaying = false
            isBuffering = false
            isActive = false
            errorMessage = "这一章没有可朗读的正文"
            life.showNotice("当前页暂无可朗读的正文")
            return
        }
        sentences = list
        sentencesSnapshot = list
        totalSentences = list.count
        chapterSpeakers = []
        sentenceSpeakers = [:]
        sentenceEmotions = [:]
        sentenceIrodoriLines = [:]
        sentenceStyles = [:]
        prefetchedNextChapterKey = nil
        scriptMode = ""
        bgListeningAccumulated = 0
        bgListeningLastTick = nil
        Task { @MainActor [weak self, weak life] in
            guard let life else { return }
            let fetched = await life.fetchTTSPronunciations(bookId: session.book.id)
            guard let self, self.isActive, self.activeBook?.id == session.book.id else { return }
            let nextDigest = Self.pronunciationDigest(rules: fetched, bookId: session.book.id)
            if nextDigest != self.activePronDigest {
                self.activePronDigest = nextDigest
                self.onPronunciationDictionaryChanged()
            }
        }

        let startIdx: Int
        if let reqId = startingAtSentenceId, let found = list.firstIndex(where: { $0.id == reqId }) {
            startIdx = found
        } else {
            if let visIdx = await session.controller.getVisibleSentenceIndex(), list.indices.contains(visIdx) {
                startIdx = visIdx
            } else {
                startIdx = list.firstIndex(where: { $0.visible }) ?? 0
            }
        }
        await prepareOpeningScriptAndPlay(startingAt: startIdx)
    }

    /// 听书优先免 WebKit 秒起播入口：直接传入服务端或本机提取的章节句表进入播放、首窗分角与后台连播。
    func startHeadless(
        book: LibraryBook,
        chapterIndex: Int,
        chapterTitle: String,
        totalChapters: Int,
        sentences rawSentences: [ReaderTTSSentence],
        startingAt startSentenceIndex: Int = 0,
        prefs: BookPrefs,
        offlineScript: BookTTSScriptEnvelope? = nil,
        life: ShuxiModel
    ) async {
        self.life = life
        if session?.book.id != book.id { session = nil }
        let switchingBooks = isActive && activeBook?.id != book.id
        if switchingBooks {
            stop()
        } else if isActive {
            cancelPrefetches()
            stopCurrentPlaybackOnly()
        }
        let lowLang = book.language.lowercased()
        let isJa = lowLang.hasPrefix("ja") || lowLang.contains("jp")
            || rawSentences.prefix(6).contains { s in
                s.text.unicodeScalars.contains {
                    (0x3041...0x3096).contains($0.value) || (0x30A1...0x30FA).contains($0.value)
                }
            }
        applyHeadlessPrefsOrDefaults(bookLang: book.language, isJapanese: isJa, prefs: prefs, life: life)
        activeBook = book
        activeChapterIndex = chapterIndex
        activeChapterTitle = chapterTitle
        if totalChapters > 0 { activeTotalChapters = totalChapters }
        activePronDigest = Self.pronunciationDigest(rules: life.books.ttsPronunciations, bookId: book.id)

        errorMessage = nil
        fallbackReason = nil
        usingOfflineFallback = false
        userTurnedAway = true
        slowReplayActive = false
        slowReplayTargetIndex = nil
        sessionGeneration &+= 1
        let gen = sessionGeneration
        chapterSwitchTask?.cancel()
        chapterSwitchTask = nil
        activeOfflineUtterance = nil
        isActive = true
        isBuffering = true
        configureAudioSession()
        configureRemoteCommands()
        activeBookArtwork = await life.bookCover(book)
        guard gen == sessionGeneration, isActive, activeBook?.id == book.id else { return }

        guard !rawSentences.isEmpty else {
            cancelPrefetches()
            stopCurrentPlaybackOnly()
            isPlaying = false
            isBuffering = false
            isActive = false
            errorMessage = "这一章没有可朗读的正文"
            return
        }
        sentences = rawSentences
        sentencesSnapshot = rawSentences
        totalSentences = rawSentences.count
        chapterSpeakers = []
        sentenceSpeakers = [:]
        sentenceEmotions = [:]
        sentenceIrodoriLines = [:]
        sentenceStyles = [:]
        prefetchedNextChapterKey = nil
        scriptMode = ""
        bgListeningAccumulated = 0
        bgListeningLastTick = nil
        if let offlineScript {
            applyScriptEnvelope(offlineScript, mergePartial: false)
        }
        Task { @MainActor [weak self, weak life] in
            guard let life else { return }
            let fetched = await life.fetchTTSPronunciations(bookId: book.id)
            guard let self, self.isActive, self.activeBook?.id == book.id else { return }
            let nextDigest = Self.pronunciationDigest(rules: fetched, bookId: book.id)
            if nextDigest != self.activePronDigest {
                self.activePronDigest = nextDigest
                self.onPronunciationDictionaryChanged()
            }
        }
        let clampStart = min(max(0, startSentenceIndex), rawSentences.count - 1)
        await prepareOpeningScriptAndPlay(startingAt: clampStart)
    }

    func offlineChapterSeed(bookId: Int, chapterIndex: Int) -> (title: String, totalChapters: Int, sentences: [ReaderTTSSentence], script: BookTTSScriptEnvelope?)? {
        guard let snap = loadOfflineChapterSnapshot(bookId: bookId, chapterIndex: chapterIndex),
              !snap.sentences.isEmpty else { return nil }
        let list = snap.sentences.map {
            ReaderTTSSentence(id: $0.id, pIdx: $0.pIdx, start: $0.start, end: $0.end,
                              text: $0.text, spokenText: $0.spokenText, isDialogue: $0.isDialogue, visible: false)
        }
        return (snap.chapterTitle, snap.totalChapters, list, snap.script)
    }

    func startFromSelection(pIdx: Int?, quote: String) async {
        guard let session else { return }
        let matchedId = await session.controller.findSentenceForSelection(pIdx: pIdx, quote: quote)
        if isActive, activeBook?.id == session.book.id,
           activeChapterIndex == session.currentChapterIndex,
           !sentences.isEmpty,
           let matchedId,
           let idx = sentences.firstIndex(where: { $0.id == matchedId }) {
            userTurnedAway = false
            jumpToSentence(index: idx)
            return
        }
        await start(startingAtSentenceId: matchedId)
    }

    func togglePlayPause() {
        if !isActive {
            Task { await start() }
            return
        }
        if isPlaying {
            pause()
        } else {
            resume()
        }
    }

    func pause() {
        tickBackgroundListening(forceFlush: true)
        bgListeningLastTick = nil
        isPlaying = false
        isBuffering = false
        chapterSwitchTask?.cancel()
        chapterSwitchTask = nil
        playTask?.cancel()
        playTask = nil
        progressTask?.cancel()
        progressTask = nil
        audioPlayer?.pause()
        fallbackSynth?.pauseSpeaking(at: .immediate)
        updateNowPlaying()
        syncLiveActivity(force: true)
    }

    func resume() {
        guard isActive else { return }
        configureAudioSession()
        isPlaying = true
        errorMessage = nil
        bgListeningLastTick = isReadingDetachedOrBackground ? Date() : nil
        if let player = audioPlayer, player.duration > 0, player.currentTime < player.duration {
            player.rate = Float(slowReplayActive ? min(rate, 0.8) : rate)
            player.play()
            startProgressTracking()
            updateNowPlaying()
            syncLiveActivity(force: true)
        } else if let synth = fallbackSynth, synth.isPaused {
            synth.continueSpeaking()
            updateNowPlaying()
            syncLiveActivity(force: true)
        } else {
            if chunks.isEmpty && !sentences.isEmpty {
                let safeIdx = min(max(0, currentIndex), sentences.count - 1)
                rebuildChunks(startingAt: safeIdx)
                schedulePlayCurrentChunk(initialOffset: 0)
            } else {
                schedulePlayCurrentChunk(initialOffset: activeSentenceOffset)
            }
        }
    }

    func stop() {
        sessionGeneration &+= 1
        chapterSwitchTask?.cancel()
        chapterSwitchTask = nil
        activeOfflineUtterance = nil
        sentenceLoop = false
        tickBackgroundListening(forceFlush: true)
        bgListeningLastTick = nil
        bgListeningAccumulated = 0
        cancelPrecache()
        playTask?.cancel()
        playTask = nil
        progressTask?.cancel()
        progressTask = nil
        openingScriptID = nil
        scriptTask?.cancel()
        scriptTask = nil
        preparePollTask?.cancel()
        preparePollTask = nil
        prepareStatus = nil
        cancelPrefetches()
        clearPreparedNextPlayer()
        sleepTimerTask?.cancel()
        sleepTimerTask = nil
        audioPlayer?.stop()
        audioPlayer = nil
        fallbackSynth?.stopSpeaking(at: .immediate)
        fallbackSynth = nil
        chunks.removeAll()
        sentences.removeAll()
        sentencesSnapshot.removeAll()
        chapterSpeakers.removeAll()
        sentenceSpeakers.removeAll()
        sentenceEmotions.removeAll()
        prefetchedNextChapterKey = nil
        activeChunkTimings.removeAll()
        currentChunkIndex = 0
        activeSentenceOffset = 0
        currentIndex = 0
        totalSentences = 0
        isPlaying = false
        isBuffering = false
        isActive = false
        scriptLoading = false
        scriptMode = ""
        userTurnedAway = false
        slowReplayActive = false
        slowReplayTargetIndex = nil
        sleepRemainingSeconds = nil
        sleepAtChapterEnd = false
        usingOfflineFallback = false
        fallbackReason = nil
        currentText = ""
        currentRole = .narration
        currentSpeaker = "旁白"
        activeBook = nil
        activeBookArtwork = nil
        activeChapterIndex = 0
        activeTotalChapters = 0
        activeChapterTitle = ""
        spokenCount = 0
        session?.controller.clearTtsHighlight()
        MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
        ShuxiLiveActivityManager.shared.update(nil)
        teardownObservers()
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    /// 锁屏与耳机 ±15 秒快进/快退：块内直接丝滑 seek，越界自动衔接上/下一块。
    func skip(seconds delta: Double) {
        guard isActive, !sentences.isEmpty else { return }
        clearSlowReplayState()
        if !usingOfflineFallback,
           let player = audioPlayer,
           player.duration > 0,
           chunks.indices.contains(currentChunkIndex) {
            let chunk = chunks[currentChunkIndex]
            let target = player.currentTime + delta
            if target >= 0, target < max(0.05, player.duration - 0.15) {
                player.currentTime = target
                let off = Self.activeSentenceOffset(atMs: Int((target * 1000.0).rounded()), timings: activeChunkTimings)
                syncActiveSentence(chunk: chunk, offset: off)
                updateNowPlaying()
                return
            }
            if delta < 0 {
                stopCurrentPlaybackOnly()
                if currentChunkIndex > 0 {
                    currentChunkIndex -= 1
                    let lastOff = max(0, chunks[currentChunkIndex].sentences.count - 1)
                    isPlaying = true
                    schedulePlayCurrentChunk(initialOffset: lastOff)
                } else {
                    jumpToSentence(index: max(0, currentIndex - 2))
                }
                return
            } else {
                stopCurrentPlaybackOnly()
                if currentChunkIndex + 1 < chunks.count {
                    currentChunkIndex += 1
                    isPlaying = true
                    schedulePlayCurrentChunk(initialOffset: 0)
                } else {
                    Task { await advanceToNextChapter() }
                }
                return
            }
        }
        let step = delta < 0 ? -2 : 2
        let target = min(max(0, currentIndex + step), sentences.count - 1)
        if delta > 0 && currentIndex >= sentences.count - 1 {
            Task { await advanceToNextChapter() }
        } else {
            jumpToSentence(index: target)
        }
    }

    func nextSentence() {
        guard isActive, !sentences.isEmpty else { return }
        clearSlowReplayState()
        if !usingOfflineFallback,
           let player = audioPlayer,
           chunks.indices.contains(currentChunkIndex) {
            let chunk = chunks[currentChunkIndex]
            let nextOff = activeSentenceOffset + 1
            if nextOff < chunk.sentences.count, activeChunkTimings.indices.contains(nextOff) {
                let targetSec = Double(activeChunkTimings[nextOff].startMs) / 1000.0
                player.currentTime = min(max(0, targetSec), max(0, player.duration - 0.05))
                syncActiveSentence(chunk: chunk, offset: nextOff)
                if !isPlaying {
                    isPlaying = true
                    player.rate = Float(rate)
                    player.play()
                    startProgressTracking()
                }
                return
            }
        }
        stopCurrentPlaybackOnly()
        if currentChunkIndex + 1 < chunks.count {
            currentChunkIndex += 1
            isPlaying = true
            schedulePlayCurrentChunk(initialOffset: 0)
        } else if currentIndex + 1 < sentences.count {
            rebuildChunks(startingAt: currentIndex + 1)
            isPlaying = true
            schedulePlayCurrentChunk(initialOffset: 0)
        } else {
            Task { await advanceToNextChapter() }
        }
    }

    func prevSentence() {
        guard isActive, !sentences.isEmpty else { return }
        clearSlowReplayState()
        if !usingOfflineFallback,
           let player = audioPlayer,
           chunks.indices.contains(currentChunkIndex) {
            let chunk = chunks[currentChunkIndex]
            if activeSentenceOffset > 0, activeChunkTimings.indices.contains(activeSentenceOffset - 1) {
                let prevOff = activeSentenceOffset - 1
                let targetSec = Double(activeChunkTimings[prevOff].startMs) / 1000.0
                player.currentTime = max(0, targetSec)
                syncActiveSentence(chunk: chunk, offset: prevOff)
                if !isPlaying {
                    isPlaying = true
                    player.rate = Float(rate)
                    player.play()
                    startProgressTracking()
                }
                return
            }
        }
        stopCurrentPlaybackOnly()
        if currentChunkIndex > 0 {
            currentChunkIndex -= 1
            let lastOff = max(0, chunks[currentChunkIndex].sentences.count - 1)
            isPlaying = true
            schedulePlayCurrentChunk(initialOffset: lastOff)
        } else {
            let targetIdx = max(0, currentIndex - 1)
            rebuildChunks(startingAt: targetIdx)
            isPlaying = true
            schedulePlayCurrentChunk(initialOffset: 0)
        }
    }

    func jumpToSentence(index: Int, scrollReader: Bool = true) {
        guard isActive, !sentences.isEmpty else { return }
        let safeIdx = min(max(0, index), sentences.count - 1)
        clearSlowReplayState()
        if scrollReader { userTurnedAway = false }

        if !usingOfflineFallback,
           let player = audioPlayer,
           chunks.indices.contains(currentChunkIndex) {
            let chunk = chunks[currentChunkIndex]
            let off = safeIdx - chunk.startSentenceIndex
            if off >= 0, off < chunk.sentences.count, activeChunkTimings.indices.contains(off) {
                let targetSec = Double(activeChunkTimings[off].startMs) / 1000.0
                player.currentTime = min(max(0, targetSec), max(0, player.duration - 0.05))
                syncActiveSentence(chunk: chunk, offset: off)
                if !isPlaying {
                    isPlaying = true
                    player.rate = Float(rate)
                    player.play()
                    startProgressTracking()
                }
                return
            }
        }
        cancelPrefetches()
        stopCurrentPlaybackOnly()
        rebuildChunks(startingAt: safeIdx)
        isPlaying = true
        schedulePlayCurrentChunk(initialOffset: 0)
    }

    func prevParagraph() {
        guard isActive, !sentences.isEmpty else { return }
        let safeIdx = min(max(0, currentIndex), sentences.count - 1)
        let curP = sentences[safeIdx].pIdx
        if let firstOfCur = sentences.firstIndex(where: { $0.pIdx == curP }), firstOfCur < safeIdx {
            jumpToSentence(index: firstOfCur)
            return
        }
        var target = 0
        for i in stride(from: safeIdx - 1, through: 0, by: -1) {
            if sentences[i].pIdx != curP {
                let prevP = sentences[i].pIdx
                target = sentences.firstIndex(where: { $0.pIdx == prevP }) ?? i
                break
            }
        }
        jumpToSentence(index: target)
    }

    func nextParagraph() {
        guard isActive, !sentences.isEmpty else { return }
        let safeIdx = min(max(0, currentIndex), sentences.count - 1)
        let curP = sentences[safeIdx].pIdx
        if let nextIdx = sentences.indices.first(where: { $0 > safeIdx && sentences[$0].pIdx != curP }) {
            jumpToSentence(index: nextIdx)
        } else {
            Task { await advanceToNextChapter() }
        }
    }

    func prevChapter() {
        guard canGoPrevChapter else { return }
        clearSlowReplayState()
        cancelPrefetches()
        stopCurrentPlaybackOnly()
        let target = activeChapterIndex - 1
        chapterSwitchTask?.cancel()
        chapterSwitchTask = Task { [weak self] in
            await self?.switchChapter(to: target, stepDirection: -1)
        }
    }

    func nextChapter() {
        guard canGoNextChapter else { return }
        clearSlowReplayState()
        cancelPrefetches()
        stopCurrentPlaybackOnly()
        let target = activeChapterIndex + 1
        chapterSwitchTask?.cancel()
        chapterSwitchTask = Task { [weak self] in
            await self?.switchChapter(to: target, stepDirection: 1)
        }
    }

    func jumpToChapter(_ index: Int) {
        guard isActive else { return }
        let clamped = max(0, activeTotalChapters > 0 ? min(index, activeTotalChapters - 1) : index)
        let dir = clamped >= activeChapterIndex ? 1 : -1
        clearSlowReplayState()
        cancelPrefetches()
        stopCurrentPlaybackOnly()
        chapterSwitchTask?.cancel()
        chapterSwitchTask = Task { [weak self] in
            await self?.switchChapter(to: clamped, stepDirection: dir)
        }
    }

    /// 日语听力精听：重听当前这一句，或 0.8x 慢听一遍并在下一句自动恢复原语速。
    func replayCurrentSentence(slow: Bool) {
        guard isActive, !sentences.isEmpty else { return }
        let safeIdx = min(max(0, currentIndex), sentences.count - 1)
        slowReplayActive = slow
        slowReplayTargetIndex = slow ? safeIdx : nil
        let targetRate = slow ? min(rate, 0.8) : rate

        if !usingOfflineFallback,
           let player = audioPlayer,
           chunks.indices.contains(currentChunkIndex) {
            let chunk = chunks[currentChunkIndex]
            let off = safeIdx - chunk.startSentenceIndex
            if off >= 0, off < chunk.sentences.count, activeChunkTimings.indices.contains(off) {
                let targetSec = Double(activeChunkTimings[off].startMs) / 1000.0
                player.currentTime = min(max(0, targetSec), max(0, player.duration - 0.05))
                player.rate = Float(targetRate)
                syncActiveSentence(chunk: chunk, offset: off)
                if !isPlaying {
                    isPlaying = true
                    player.play()
                    startProgressTracking()
                }
                updateNowPlaying()
                return
            }
        }
        stopCurrentPlaybackOnly()
        rebuildChunks(startingAt: safeIdx)
        isPlaying = true
        schedulePlayCurrentChunk(initialOffset: 0)
    }

    private func clearSlowReplayState() {
        slowReplayActive = false
        slowReplayTargetIndex = nil
        audioPlayer?.rate = Float(rate)
    }

    /// 防抢屏：用户手动翻页 / 拖进度条 / 点目录时暂停自动翻页跟随，声音照旧播。
    func noteUserTurnedPage() {
        guard isActive, let session, activeBook?.id == session.book.id else { return }
        userTurnedAway = true
    }

    func followFromCurrentPage() async {
        guard isActive, let session, activeBook?.id == session.book.id else { return }
        userTurnedAway = false
        if session.currentChapterIndex == activeChapterIndex && !sentences.isEmpty {
            let visIdx = await session.controller.getVisibleSentenceIndex()
            let target = (visIdx != nil && sentences.indices.contains(visIdx!)) ? visIdx! : (sentences.firstIndex(where: \.visible) ?? 0)
            jumpToSentence(index: target, scrollReader: true)
            return
        }
        cancelPrefetches()
        stopCurrentPlaybackOnly()
        isBuffering = true
        let list = await session.controller.getChapterSentences()
        guard !list.isEmpty else {
            isBuffering = false
            return
        }
        activeChapterIndex = session.currentChapterIndex
        activeChapterTitle = session.displayChapter
        sentences = list
        sentencesSnapshot = list
        totalSentences = list.count
        chapterSpeakers = []
        sentenceSpeakers = [:]
        sentenceEmotions = [:]
        sentenceIrodoriLines = [:]
        sentenceStyles = [:]
        prefetchedNextChapterKey = nil
        scriptMode = ""
        let visIdx = await session.controller.getVisibleSentenceIndex()
        let target = (visIdx != nil && list.indices.contains(visIdx!)) ? visIdx! : (list.firstIndex(where: \.visible) ?? 0)
        await prepareOpeningScriptAndPlay(startingAt: target)
    }

    func jumpBackToReadingPosition() {
        syncReaderToActivePlaybackIfNeeded(followActiveChapter: true)
    }

    func setRate(_ newRate: Double) {
        let clamped = min(max(newRate, 0.75), 2.0)
        rate = clamped
        slowReplayActive = false
        slowReplayTargetIndex = nil
        audioPlayer?.rate = Float(clamped)
        session?.updatePrefs { $0.ttsRate = clamped }
        updateNowPlaying()
    }

    func setVoice(model newModel: String, voiceId newVoice: String) {
        let normalizedModel = newVoice.hasPrefix("irodori:") ? "irodori-v5" : newModel
        var normalizedVoice = newVoice
        if normalizedModel != "edge-neural" && normalizedModel != "irodori-v5" && normalizedVoice.hasPrefix("irodori:") {
            normalizedVoice = ""
        }
        guard normalizedModel != model || normalizedVoice != voiceId else { return }
        let engineChanged = (normalizedModel == "edge-neural") != (model == "edge-neural")
        model = normalizedModel
        voiceId = normalizedVoice
        if normalizedModel == "edge-neural", !dialogueVoiceId.isEmpty, !dialogueVoiceId.hasSuffix("Neural") {
            dialogueVoiceId = ""
        } else if normalizedModel != "edge-neural", dialogueVoiceId.hasSuffix("Neural") {
            dialogueVoiceId = ""
        }
        if engineChanged {
            speakerCast = [:]
            chapterSpeakers = []
        }
        session?.updatePrefs {
            $0.ttsModel = normalizedModel
            $0.ttsVoice = normalizedVoice
            $0.ttsDialogueVoice = self.dialogueVoiceId
        }
        reloadFromCurrentSentence()
        if engineChanged && multiVoice {
            loadChapterScriptIfNeeded(refresh: false)
        }
    }

    func setDualVoice(enabled: Bool, dialogueVoice: String? = nil) {
        dualVoice = enabled
        if let dialogueVoice {
            dialogueVoiceId = dialogueVoice
        }
        session?.updatePrefs {
            $0.ttsDualVoice = enabled
            $0.ttsDialogueVoice = self.dialogueVoiceId
        }
        reloadFromCurrentSentence()
    }

    func setMultiVoice(enabled: Bool) {
        multiVoice = enabled
        session?.updatePrefs { $0.ttsMultiVoice = enabled }
        reloadFromCurrentSentence()
        if enabled {
            loadChapterScriptIfNeeded(refresh: false)
        }
    }

    func setActing(narration: Bool, level: Int) {
        if !emotionTags { narrationLevel = 0; dialogueLevel = 0 }
        if narration { narrationLevel = level } else { dialogueLevel = level }
        emotionTags = narrationLevel > 0 || dialogueLevel > 0
        session?.updatePrefs {
            $0.ttsNarration = narrationLevel
            $0.ttsDialogue = dialogueLevel
            $0.ttsEmotionTags = emotionTags
            $0.ttsVoice = voiceId
        }
        reloadFromCurrentSentence()
    }

    func setSpeakerPause(_ ms: Int) {
        speakerPauseMs = ms
        session?.updatePrefs { $0.ttsPauseMs = ms }
    }

    func onPronunciationDictionaryChanged() {
        clearPreparedNextPlayer()
        if isActive && !sentences.isEmpty {
            reloadFromCurrentSentence()
        }
    }

    func overrideSpeakerVoice(speaker: String, voiceId newVoiceId: String) async {
        let cleanSpeaker = speaker.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanSpeaker.isEmpty else { return }
        speakerCast[cleanSpeaker] = newVoiceId
        for i in chapterSpeakers.indices where chapterSpeakers[i].name == cleanSpeaker {
            chapterSpeakers[i].voiceId = newVoiceId
        }
        reloadFutureOrCurrentAfterCastChange(affectedSpeaker: cleanSpeaker)
        if let life, let bid = activeBook?.id {
            if let env = await life.updateBookTTSCast(bookId: bid, model: model, speaker: cleanSpeaker, voiceId: newVoiceId) {
                speakerCast = env.cast
            }
        }
    }

    func resetBookCast() async {
        speakerCast = [:]
        if let life, let bid = activeBook?.id {
            _ = await life.updateBookTTSCast(bookId: bid, model: model, reset: true)
        }
        loadChapterScriptIfNeeded(refresh: true)
    }

    func refreshChapterScript() {
        loadChapterScriptIfNeeded(refresh: true)
    }

    func saveCurrentAsLangDefault() async -> Bool {
        guard let life else { return false }
        let lang = currentBookLangCode
        let profile = BookTTSLangProfile(
            model: model,
            voice: voiceId,
            rate: rate,
            dualVoice: dualVoice,
            multiVoice: multiVoice,
            dialogueVoice: dialogueVoiceId,
            emotionTags: emotionTags
        )
        return await life.saveTTSDefaults(lang: lang, profile: profile) != nil
    }

    func toggleVoiceInCastPool(_ refId: String) async {
        guard let life, !refId.isEmpty else { return }
        var pool = life.books.ttsDefaults.castPool
        if let idx = pool.firstIndex(of: refId) {
            pool.remove(at: idx)
        } else {
            pool.insert(refId, at: 0)
            if pool.count > 24 { pool = Array(pool.prefix(24)) }
        }
        life.books.ttsDefaults.castPool = pool
        _ = await life.saveTTSDefaults(castPool: pool)
    }

    private func reloadFutureOrCurrentAfterCastChange(affectedSpeaker: String) {
        guard isActive, !sentences.isEmpty else { return }
        if currentSpeaker == affectedSpeaker {
            reloadFromCurrentSentence()
        } else {
            rebuildFutureChunksKeepingCurrent()
        }
    }

    /// 离线兜底状态下允许用户点一下直接重连云端合成，不必退出重开。
    func retryCloudPlayback() {
        guard isActive, !sentences.isEmpty else { return }
        usingOfflineFallback = false
        fallbackReason = nil
        isPlaying = true
        reloadFromCurrentSentence()
    }

    private func reloadFromCurrentSentence() {
        cancelPrefetches()
        stopCurrentPlaybackOnly()
        guard isActive, !sentences.isEmpty else { return }
        rebuildChunks(startingAt: min(max(0, currentIndex), sentences.count - 1))
        if isPlaying {
            schedulePlayCurrentChunk(initialOffset: 0)
        }
    }

    func setSleepMinutes(_ minutes: Int?) {
        sleepTimerTask?.cancel()
        sleepTimerTask = nil
        sleepAtChapterEnd = false
        guard let minutes, minutes > 0 else {
            sleepRemainingSeconds = nil
            return
        }
        sleepRemainingSeconds = minutes * 60
        sleepTimerTask = Task { [weak self] in
            while !Task.isCancelled {
                do { try await Task.sleep(for: .seconds(1)) } catch { return }
                guard let self, let rem = self.sleepRemainingSeconds else { return }
                if rem <= 1 {
                    self.sleepRemainingSeconds = nil
                    self.pause()
                    return
                }
                self.sleepRemainingSeconds = rem - 1
            }
        }
    }

    func toggleSleepAtChapterEnd() {
        sleepTimerTask?.cancel()
        sleepTimerTask = nil
        sleepRemainingSeconds = nil
        sleepAtChapterEnd.toggle()
        if sleepAtChapterEnd { sentenceLoop = false }
    }

    // MARK: - 多角色剧本分角、整段连读管线、呼吸气口与锁屏跨章连播

    private func rebuildChunks(startingAt startIdx: Int) {
        let safeStart = min(max(0, startIdx), max(0, sentences.count - 1))
        clearPreparedNextPlayer()
        chunks = Self.buildChunks(
            sentences: sentences,
            startingAt: safeStart,
            model: model,
            narratorVoice: voiceId,
            dualVoice: dualVoice,
            multiVoice: multiVoice,
            sentenceSpeakers: sentenceSpeakers,
            speakerCast: speakerCast,
            emotionTags: !isEdgeEngine && emotionTags,
            sentenceEmotions: sentenceEmotions,
            sentenceIrodoriLines: sentenceIrodoriLines,
            sentenceStyles: sentenceStyles,
            narrationLevel: narrationLevel, dialogueLevel: dialogueLevel
        )
        currentChunkIndex = 0
        activeSentenceOffset = 0
        activeChunkTimings = []
        currentIndex = safeStart
        if let firstChunk = chunks.first, let first = firstChunk.sentences.first {
            currentText = first.text
            currentRole = firstChunk.role
            currentSpeaker = firstChunk.speakerName
        }
    }

    /// 单章分角结果回包或用户修改配音后，绝不打断正在发声的这一块，只无缝重排后续未播区块，并尽量保留内容与声线未变的在途预取。
    private func rebuildFutureChunksKeepingCurrent() {
        guard isActive, !sentences.isEmpty, chunks.indices.contains(currentChunkIndex) else { return }
        let cur = chunks[currentChunkIndex]
        if let curSent = cur.sentences.indices.contains(activeSentenceOffset) ? cur.sentences[activeSentenceOffset] : cur.sentences.first,
           let sp = sentenceSpeakers[curSent.id], !sp.isEmpty {
            currentSpeaker = sp
        }
        let nextStart = cur.startSentenceIndex + cur.sentences.count
        let prefix = Array(chunks[...currentChunkIndex])
        if nextStart < sentences.count {
            let tail = Self.buildChunks(
                sentences: sentences,
                startingAt: nextStart,
                model: model,
                narratorVoice: voiceId,
                dualVoice: dualVoice,
                multiVoice: multiVoice,
                sentenceSpeakers: sentenceSpeakers,
                speakerCast: speakerCast,
                emotionTags: !isEdgeEngine && emotionTags,
                sentenceEmotions: sentenceEmotions,
                sentenceIrodoriLines: sentenceIrodoriLines,
                sentenceStyles: sentenceStyles,
                narrationLevel: narrationLevel, dialogueLevel: dialogueLevel
            )
            chunks = prefix + tail
            let curPool = life?.books.ttsDefaults.castPool ?? []
            let window = Self.prefetchWindowIndices(chunks: chunks, after: currentChunkIndex, rate: rate, isJapanese: isBookJapanese)
            var keepKeys = Set<String>()
            var nextChunkKey: String? = nil
            for (pos, idx) in window.enumerated() {
                let ck = chunks[idx]
                let vId = Self.resolveVoiceId(
                    for: ck.role,
                    model: model,
                    primaryVoice: voiceId,
                    dualVoice: dualVoice,
                    dialogueVoice: dialogueVoiceId,
                    isJapanese: isBookJapanese,
                    speakerName: ck.speakerName,
                    voiceOverride: ck.voiceOverride,
                    multiVoice: multiVoice,
                    speakerCast: speakerCast,
                    preferredPool: curPool
                )
                let key = chunkKeyFor(chunk: ck, model: model, voiceId: vId)
                keepKeys.insert(key)
                if pos == 0 { nextChunkKey = key }
            }
            for k in Array(prefetchTasks.keys) where !keepKeys.contains(k) {
                prefetchTasks.removeValue(forKey: k)?.cancel()
                inFlightPrefetchKeys.remove(k)
            }
            if preparedNextCacheKey != nextChunkKey {
                clearPreparedNextPlayer()
            }
            if isPlaying {
                prefetchUpcomingChunks(
                    after: currentChunkIndex,
                    model: model,
                    primary: voiceId,
                    dual: dualVoice,
                    multi: multiVoice,
                    dialogue: dialogueVoiceId,
                    cast: speakerCast,
                    pool: curPool,
                    isJa: isBookJapanese
                )
            }
        } else {
            cancelPrefetches()
            chunks = prefix
        }
    }

    private func applyScriptEnvelope(_ env: BookTTSScriptEnvelope, mergePartial: Bool) {
        self.scriptMode = env.mode
        if !env.cast.isEmpty {
            if mergePartial {
                for (k, v) in env.cast { self.speakerCast[k] = v }
            } else {
                self.speakerCast = env.cast
            }
        }
        if mergePartial {
            var existingByName = Dictionary(uniqueKeysWithValues: self.chapterSpeakers.map { ($0.name, $0) })
            for sp in env.speakers { existingByName[sp.name] = sp }
            self.chapterSpeakers = existingByName.values.sorted { ($0.lineCount, $1.name) > ($1.lineCount, $0.name) }
            for (k, v) in env.assignments {
                if let sid = Int(k), !v.isEmpty { self.sentenceSpeakers[sid] = v }
            }
            for (k, v) in env.emotions {
                if let sid = Int(k), !v.isEmpty { self.sentenceEmotions[sid] = v }
            }
            for (k, v) in env.irodoriLines {
                if let sid = Int(k), !v.isEmpty { self.sentenceIrodoriLines[sid] = v }
            }
            for (k, v) in env.styleCaptions {
                if let sid = Int(k), !v.isEmpty { self.sentenceStyles[sid] = v }
            }
        } else {
            self.chapterSpeakers = env.speakers
            var mapped: [Int: String] = [:]
            mapped.reserveCapacity(env.assignments.count)
            for (k, v) in env.assignments {
                if let sid = Int(k), !v.isEmpty { mapped[sid] = v }
            }
            self.sentenceSpeakers = mapped
            var emoMap: [Int: String] = [:]
            emoMap.reserveCapacity(env.emotions.count)
            for (k, v) in env.emotions {
                if let sid = Int(k), !v.isEmpty { emoMap[sid] = v }
            }
            self.sentenceEmotions = emoMap
            var iroMap: [Int: String] = [:]
            iroMap.reserveCapacity(env.irodoriLines.count)
            for (k, v) in env.irodoriLines {
                if let sid = Int(k), !v.isEmpty { iroMap[sid] = v }
            }
            self.sentenceIrodoriLines = iroMap
            var styleMap: [Int: String] = [:]
            styleMap.reserveCapacity(env.styleCaptions.count)
            for (k, v) in env.styleCaptions {
                if let sid = Int(k), !v.isEmpty { styleMap[sid] = v }
            }
            self.sentenceStyles = styleMap
        }
        self.rebuildFutureChunksKeepingCurrent()
    }

    private func offlineSnapshotURL(bookId: Int, chapterIndex: Int) -> URL {
        BookLocalStore.shared.ttsCacheDir.appendingPathComponent("offline_ch_\(bookId)_\(chapterIndex).json")
    }

    private struct OfflineChapterSnapshot: Codable {
        var chapterTitle: String
        var totalChapters: Int
        var sentences: [BookTTSServerSentence]
        var script: BookTTSScriptEnvelope?
    }

    private func saveOfflineChapterSnapshot(
        bookId: Int,
        chapterIndex: Int,
        title: String,
        totalChapters: Int,
        sentences: [ReaderTTSSentence],
        script: BookTTSScriptEnvelope?
    ) {
        let serverSents = sentences.map { s in
            BookTTSServerSentence(id: s.id, pIdx: s.pIdx, start: s.start, end: s.end, text: s.text, spokenText: s.spokenText, isDialogue: s.isDialogue, visible: s.visible)
        }
        let snap = OfflineChapterSnapshot(chapterTitle: title, totalChapters: totalChapters, sentences: serverSents, script: script)
        let url = offlineSnapshotURL(bookId: bookId, chapterIndex: chapterIndex)
        if let data = try? JSONEncoder().encode(snap) {
            try? data.write(to: url, options: .atomic)
        }
    }

    private func loadOfflineChapterSnapshot(bookId: Int, chapterIndex: Int) -> OfflineChapterSnapshot? {
        let url = offlineSnapshotURL(bookId: bookId, chapterIndex: chapterIndex)
        guard let data = try? Data(contentsOf: url) else { return nil }
        return try? JSONDecoder().decode(OfflineChapterSnapshot.self, from: data)
    }

    /// 起播或跨章时最多等待 2.0s 让首窗/已精标台本就绪，消除每章第 0 块丢演技与错用旁白音。
    private func prepareOpeningScriptAndPlay(startingAt startIdx: Int) async {
        openingScriptID = nil
        let wantEmotionScript = !isEdgeEngine && emotionTags && (narrationLevel > 0 || dialogueLevel > 0)
        if multiVoice || wantEmotionScript {
            isPlaying = true
            isBuffering = true
            // 先建立信号再开始加载，离线时同步完成也不会丢失唤醒。
            // 每次起播独享一个信号，超时只结束等待，后台仍可补齐整章。
            let (ready, signal) = AsyncStream<Void>.makeStream()
            let id = UUID()
            loadChapterScriptIfNeeded(refresh: false, opening: signal)
            openingScriptID = id
            let timeout = Task {
                try? await Task.sleep(for: .seconds(2))
                signal.finish()
            }
            var iterator = ready.makeAsyncIterator()
            _ = await iterator.next()
            timeout.cancel()
            guard openingScriptID == id, isActive, isPlaying, !Task.isCancelled else { return }
            openingScriptID = nil
        }
        rebuildChunks(startingAt: startIdx)
        isPlaying = true
        schedulePlayCurrentChunk(initialOffset: 0)
    }

    private func loadChapterScriptIfNeeded(refresh: Bool, opening: AsyncStream<Void>.Continuation? = nil) {
        scriptTask?.cancel()
        scriptTask = nil
        preparePollTask?.cancel()
        preparePollTask = nil
        prepareStatus = nil
        let wantEmotionScript = !isEdgeEngine && emotionTags && (narrationLevel > 0 || dialogueLevel > 0)
        guard isActive, (multiVoice || wantEmotionScript), let life, let bid = activeBook?.id, !sentences.isEmpty else {
            opening?.finish()
            scriptLoading = false
            return
        }
        let chIdx = activeChapterIndex
        let lang = activeBookLang
        let curModel = model
        let curNarrator = voiceId
        let sents = sentences
        let focusId = sents.indices.contains(currentIndex) ? sents[currentIndex].id : sents.first?.id
        scriptLoading = true
        scriptTask = Task { [weak self] in
            defer { opening?.finish() }
            guard let self else { return }
            // 长章节冷启动采用两段式分角：先 2 秒极速完成当前位置前 ~28 句，再在后台补齐整章并永久落盘
            if !refresh && sents.count > 36 {
                if let fastEnv = await life.fetchBookTTSScript(
                    bookId: bid,
                    chapterIndex: chIdx,
                    lang: lang,
                    model: curModel,
                    narratorVoice: curNarrator,
                    sentences: sents,
                    refresh: false,
                    windowOnly: true,
                    focusStartId: focusId
                ) {
                    guard !Task.isCancelled, self.isActive,
                          self.activeBook?.id == bid,
                          self.activeChapterIndex == chIdx else { return }
                    self.applyScriptEnvelope(fastEnv, mergePartial: fastEnv.partial)
                    opening?.finish()
                    if !fastEnv.partial {
                        // 已命中全章永久缓存，无需二次请求
                        self.scriptLoading = false
                        if lang == "ja", fastEnv.mode != "prepared" {
                            self.scheduleAutoPrepareIfNeeded(
                                bookId: bid, chapterIndex: chIdx, lang: lang, model: curModel, narratorVoice: curNarrator
                            )
                        }
                        return
                    }
                }
            }
            let env = await life.fetchBookTTSScript(
                bookId: bid,
                chapterIndex: chIdx,
                lang: lang,
                model: curModel,
                narratorVoice: curNarrator,
                sentences: sents,
                refresh: refresh,
                windowOnly: false
            )
            guard !Task.isCancelled, self.isActive,
                  self.activeBook?.id == bid,
                  self.activeChapterIndex == chIdx else { return }
            self.scriptLoading = false
            if let env {
                self.applyScriptEnvelope(env, mergePartial: false)
                if lang == "ja", env.mode != "prepared" {
                    self.scheduleAutoPrepareIfNeeded(
                        bookId: bid, chapterIndex: chIdx, lang: lang, model: curModel, narratorVoice: curNarrator
                    )
                }
            } else if let offline = self.loadOfflineChapterSnapshot(bookId: bid, chapterIndex: chIdx)?.script {
                self.applyScriptEnvelope(offline, mergePartial: false)
            } else {
                self.scheduleAutoPrepareIfNeeded(
                    bookId: bid, chapterIndex: chIdx, lang: lang, model: curModel, narratorVoice: curNarrator
                )
            }
        }
    }

    private func scheduleAutoPrepareIfNeeded(
        bookId bid: Int, chapterIndex chIdx: Int, lang: String, model curModel: String, narratorVoice curNarrator: String
    ) {
        guard lang == "ja", multiVoice, let life else { return }
        preparePollTask?.cancel()
        preparePollTask = Task { [weak self] in
            guard let self else { return }
            var st = await life.fetchBookTTSPrepareStatus(bookId: bid)
            guard !Task.isCancelled, self.isActive, self.activeBook?.id == bid, self.activeChapterIndex == chIdx else { return }
            self.prepareStatus = st
            if st?.isFullReady == true { return }
            if st == nil || (!(st?.running ?? false) && !(st?.isFullReady ?? false)) {
                if let triggered = await life.triggerBookTTSPrepare(bookId: bid, priorityChapter: chIdx) {
                    st = triggered
                    self.prepareStatus = triggered
                }
            }
            var lastDirected = st?.directedChapterIndices ?? []
            var lastVoices = st?.voicesBoundCount ?? 0
            for _ in 0..<24 {
                try? await Task.sleep(for: .seconds(4))
                guard !Task.isCancelled, self.isActive, self.activeBook?.id == bid, self.activeChapterIndex == chIdx else { return }
                guard let next = await life.fetchBookTTSPrepareStatus(bookId: bid) else { continue }
                self.prepareStatus = next
                let newlyDirected = next.directedChapterIndices.contains(chIdx) && !lastDirected.contains(chIdx)
                let voicesImproved = next.voicesBoundCount > lastVoices
                if newlyDirected || voicesImproved || !next.running {
                    if let fresh = await life.fetchBookTTSScript(
                        bookId: bid, chapterIndex: chIdx, lang: lang, model: curModel,
                        narratorVoice: curNarrator, sentences: self.sentences, refresh: false, windowOnly: false
                    ), !Task.isCancelled, self.isActive, self.activeBook?.id == bid, self.activeChapterIndex == chIdx {
                        self.applyScriptEnvelope(fresh, mergePartial: false)
                    }
                    lastDirected = next.directedChapterIndices
                    lastVoices = next.voicesBoundCount
                }
                if next.isFullReady || (!next.running && next.directedChapterIndices.contains(chIdx)) { break }
            }
        }
    }

    /// 本章听过半时静默预分角下一章（严格单章隔离、零剧透），翻章秒切多角色声线。
    private func prefetchNextChapterScriptIfNeeded() {
        guard isActive, multiVoice, let life, let bid = activeBook?.id, sentences.count >= 8 else { return }
        guard currentIndex >= sentences.count / 2 else { return }
        let nextCh = activeChapterIndex + 1
        if activeTotalChapters > 0 && nextCh >= activeTotalChapters { return }
        let key = "\(bid):\(nextCh):\(model)"
        guard prefetchedNextChapterKey != key else { return }
        prefetchedNextChapterKey = key
        let lang = activeBookLang
        let curModel = model
        let curNarrator = voiceId
        Task.detached(priority: .utility) { [weak life] in
            guard let life else { return }
            _ = await life.fetchBookTTSScript(
                bookId: bid,
                chapterIndex: nextCh,
                lang: lang,
                model: curModel,
                narratorVoice: curNarrator,
                sentences: [],
                refresh: false
            )
        }
    }

    // MARK: - 离线缓存后 N 章听书（Wi-Fi 预下载供地铁/飞行离线畅听）

    func cancelPrecache() {
        precacheTask?.cancel()
        precacheTask = nil
        if precaching {
            precaching = false
            precacheProgressText = ""
            precacheFraction = 0
        }
    }

    func precacheUpcomingChapters(count: Int = 3) {
        guard !precaching, let life, let book = activeBook ?? session?.book else { return }
        let targetCount = max(1, min(count, 5))
        let startCh = isActive ? activeChapterIndex : (session?.currentChapterIndex ?? 0)
        let curModel = model
        let curPrimary = voiceId
        let curDual = dualVoice
        let curMulti = multiVoice
        let curDialogue = dialogueVoiceId
        let curEmotion = !isEdgeEngine && emotionTags
        let curNarration = narrationLevel
        let curDialogueLevel = dialogueLevel
        let curLang = currentBookLangCode
        let isJa = isBookJapanese
        let curPool = life.books.ttsDefaults.castPool

        precaching = true
        precacheFraction = 0.02
        precacheProgressText = "正在准备缓存…"

        precacheTask = Task { [weak self] in
            guard let self else { return }
            defer {
                if !Task.isCancelled {
                    self.precaching = false
                }
            }
            var cachedChapters = 0
            var scanCh = startCh
            for _ in 0..<(targetCount + 4) {
                if Task.isCancelled || cachedChapters >= targetCount { break }
                var chSents: [ReaderTTSSentence] = []
                var chTitle = ""
                var chTotal = self.activeTotalChapters
                if self.isActive && scanCh == self.activeChapterIndex && !self.sentences.isEmpty {
                    chSents = self.sentences
                    chTitle = self.activeChapterTitle
                } else if let env = await life.fetchBookTTSChapter(bookId: book.id, chapterIndex: scanCh) {
                    if env.totalChapters > 0 {
                        self.activeTotalChapters = env.totalChapters
                        chTotal = env.totalChapters
                    }
                    chTitle = env.chapterTitle
                    chSents = env.sentences.map {
                        ReaderTTSSentence(
                            id: $0.id, pIdx: $0.pIdx, start: $0.start, end: $0.end,
                            text: $0.text, spokenText: $0.spokenText, isDialogue: $0.isDialogue, visible: false
                        )
                    }
                    if chSents.isEmpty && !env.hasNext { break }
                } else {
                    break
                }
                scanCh += 1
                if chSents.isEmpty { continue }

                cachedChapters += 1
                let chIndexForScript = scanCh - 1
                self.precacheProgressText = "正在分角第 \(cachedChapters)/\(targetCount) 章…"
                var chSpeakers: [Int: String] = [:]
                var chEmotions: [Int: String] = [:]
                var chIroLines: [Int: String] = [:]
                var chStyles: [Int: String] = [:]
                var chCast = self.speakerCast
                var cachedScriptEnv: BookTTSScriptEnvelope? = nil
                let wantEmotionScript = curModel != "edge-neural" && curEmotion && (curNarration > 0 || curDialogueLevel > 0)
                if (curMulti || wantEmotionScript), let scriptEnv = await life.fetchBookTTSScript(
                    bookId: book.id,
                    chapterIndex: chIndexForScript,
                    lang: curLang,
                    model: curModel,
                    narratorVoice: curPrimary,
                    sentences: chSents,
                    refresh: false
                ) {
                    cachedScriptEnv = scriptEnv
                    if !scriptEnv.cast.isEmpty { chCast = scriptEnv.cast }
                    for (k, v) in scriptEnv.assignments { if let sid = Int(k) { chSpeakers[sid] = v } }
                    for (k, v) in scriptEnv.emotions { if let sid = Int(k) { chEmotions[sid] = v } }
                    for (k, v) in scriptEnv.irodoriLines { if let sid = Int(k) { chIroLines[sid] = v } }
                    for (k, v) in scriptEnv.styleCaptions { if let sid = Int(k) { chStyles[sid] = v } }
                }
                self.saveOfflineChapterSnapshot(
                    bookId: book.id,
                    chapterIndex: chIndexForScript,
                    title: chTitle,
                    totalChapters: chTotal,
                    sentences: chSents,
                    script: cachedScriptEnv
                )

                let chChunks = Self.buildChunks(
                    sentences: chSents,
                    startingAt: 0,
                    model: curModel,
                    narratorVoice: curPrimary,
                    dualVoice: curDual,
                    multiVoice: curMulti,
                    sentenceSpeakers: chSpeakers,
                    speakerCast: chCast,
                    emotionTags: curEmotion,
                    sentenceEmotions: chEmotions,
                    sentenceIrodoriLines: chIroLines,
                    sentenceStyles: chStyles,
                    narrationLevel: curNarration, dialogueLevel: curDialogueLevel
                )
                let totalChunks = max(1, chChunks.count)
                var completed = 0
                let isIroPrecache = isJa && (Self.usesIrodori(model: curModel, voiceId: curPrimary)
                    || chCast.values.contains { $0.hasPrefix("irodori:") })
                let concurrency = isIroPrecache ? 1 : ((curModel == "edge-neural") ? 2 : 3)
                var nextIdx = 0
                await withTaskGroup(of: Void.self) { group in
                    func enqueueNext() {
                        guard nextIdx < chChunks.count else { return }
                        let ck = chChunks[nextIdx]
                        nextIdx += 1
                        let vId = Self.resolveVoiceId(
                            for: ck.role,
                            model: curModel,
                            primaryVoice: curPrimary,
                            dualVoice: curDual,
                            dialogueVoice: curDialogue,
                            isJapanese: isJa,
                            speakerName: ck.speakerName,
                            voiceOverride: ck.voiceOverride,
                            multiVoice: curMulti,
                            speakerCast: chCast,
                            preferredPool: curPool
                        )
                        group.addTask { [weak self] in
                            guard let self, !Task.isCancelled else { return }
                            _ = await self.fetchChunkWithReason(chunk: ck, model: curModel, voiceId: vId, retries: 1)
                        }
                    }
                    for _ in 0..<min(concurrency, chChunks.count) { enqueueNext() }
                    while await group.next() != nil {
                        if Task.isCancelled {
                            group.cancelAll()
                            return
                        }
                        completed += 1
                        self.precacheProgressText = "正在缓存第 \(cachedChapters)/\(targetCount) 章（\(completed)/\(totalChunks) 段）"
                        let baseFrac = Double(cachedChapters - 1) / Double(targetCount)
                        let segFrac = Double(completed) / Double(totalChunks) / Double(targetCount)
                        self.precacheFraction = min(0.99, baseFrac + segFrac)
                        enqueueNext()
                    }
                }
                if Task.isCancelled { return }
            }
            guard !Task.isCancelled else { return }
            self.precacheFraction = 1.0
            self.precacheProgressText = cachedChapters > 0 ? "已离线缓存 \(cachedChapters) 章，断网也能听" : "没有更多可缓存的章节"
        }
    }

    private func stopCurrentPlaybackOnly() {
        playTask?.cancel()
        playTask = nil
        progressTask?.cancel()
        progressTask = nil
        audioPlayer?.stop()
        audioPlayer = nil
        clearPreparedNextPlayer()
        fallbackSynth?.stopSpeaking(at: .immediate)
    }

    private func chunkKeyFor(chunk: TTSPlaybackChunk, model: String, voiceId: String) -> String {
        let sentTexts = chunk.sentences.map(\.spokenText)
        let bid = activeBook?.id ?? session?.book.id ?? 0
        let pronRev = life?.books.ttsPronunciationRevision ?? 0
        let isIro = Self.usesIrodori(model: model, voiceId: voiceId)
        return Self.chunkCacheKey(
            text: chunk.joinedText,
            sentences: sentTexts,
            model: model,
            voiceId: voiceId,
            pronRev: pronRev,
            bookId: bid,
            pronDigest: activePronDigest,
            actingLevel: isIro ? chunk.actingLevel : nil,
            styleCaption: isIro ? chunk.styleCaption : ""
        )
    }

    private func cancelPrefetches() {
        for t in prefetchTasks.values { t.cancel() }
        prefetchTasks.removeAll()
        inFlightPrefetchKeys.removeAll()
        clearPreparedNextPlayer()
    }

    private func clearPreparedNextPlayer() {
        preparedNextPlayer?.stop()
        preparedNextPlayer = nil
        preparedNextCacheKey = nil
        preparedNextTimings = []
    }

    private func prepareNextPlayerIfMatching(cacheKey: String, fetched: TTSFetchedChunk) {
        let nextIdx = currentChunkIndex + 1
        guard isActive, chunks.indices.contains(nextIdx), !fetched.data.isEmpty else { return }
        let nextChunk = chunks[nextIdx]
        let nextVoice = Self.resolveVoiceId(
            for: nextChunk.role,
            model: model,
            primaryVoice: voiceId,
            dualVoice: dualVoice,
            dialogueVoice: dialogueVoiceId,
            isJapanese: isBookJapanese,
            speakerName: nextChunk.speakerName,
            voiceOverride: nextChunk.voiceOverride,
            multiVoice: multiVoice,
            speakerCast: speakerCast,
            preferredPool: life?.books.ttsDefaults.castPool ?? []
        )
        guard chunkKeyFor(chunk: nextChunk, model: model, voiceId: nextVoice) == cacheKey else { return }
        guard preparedNextCacheKey != cacheKey || preparedNextPlayer == nil else { return }
        guard let nextPlayer = try? AVAudioPlayer(data: fetched.data) else { return }
        nextPlayer.enableRate = true
        nextPlayer.rate = Float(rate)
        nextPlayer.delegate = self
        nextPlayer.prepareToPlay()
        preparedNextCacheKey = cacheKey
        preparedNextPlayer = nextPlayer
        preparedNextTimings = fetched.timings
    }

    private(set) var spokenCount = 0

    private func advanceSpeech(_ progress: Double) {
        guard let sentence = currentSentence, UIApplication.shared.applicationState == .active else { return }
        let fraction = min(1, max(0, progress))
        let count = min(sentence.text.count, 1 + Int(Double(sentence.text.count) * fraction))
        guard count != spokenCount else { return }
        spokenCount = count
        if let session, activeBook?.id == session.book.id, session.currentChapterIndex == activeChapterIndex {
            session.controller.advanceSpeech(sentence.id, progress: fraction)
        }
    }

    private func syncActiveSentence(chunk: TTSPlaybackChunk, offset: Int) {
        guard chunk.sentences.indices.contains(offset) else { return }
        activeSentenceOffset = offset
        let sent = chunk.sentences[offset]
        currentIndex = chunk.startSentenceIndex + offset
        spokenCount = 0
        currentText = sent.text
        currentRole = chunk.role
        currentSpeaker = sentenceSpeakers[sent.id] ?? chunk.speakerName
        if let session, activeBook?.id == session.book.id, session.currentChapterIndex == activeChapterIndex {
            session.controller.highlightTtsSentence(sent.id, autoTurn: !userTurnedAway)
        }
        updateNowPlaying()
        syncLiveActivity(force: false)
        prefetchNextChapterScriptIfNeeded()
    }

    private func schedulePlayCurrentChunk(initialOffset: Int = 0, breathPauseMs: Int = 0) {
        playTask?.cancel()
        progressTask?.cancel()
        progressTask = nil
        guard isActive, isPlaying, chunks.indices.contains(currentChunkIndex) else { return }
        let chunkIdx = currentChunkIndex
        let chunk = chunks[chunkIdx]
        let clampedOffset = min(max(0, initialOffset), max(0, chunk.sentences.count - 1))
        errorMessage = nil
        syncActiveSentence(chunk: chunk, offset: clampedOffset)

        let curModel = model
        let curPrimary = voiceId
        let curDual = dualVoice
        let curMulti = multiVoice
        let curDialogue = dialogueVoiceId
        let curCast = speakerCast
        let curPool = life?.books.ttsDefaults.castPool ?? []
        let isJa = isBookJapanese

        let targetVoice = Self.resolveVoiceId(
            for: chunk.role,
            model: curModel,
            primaryVoice: curPrimary,
            dualVoice: curDual,
            dialogueVoice: curDialogue,
            isJapanese: isJa,
            speakerName: chunk.speakerName,
            voiceOverride: chunk.voiceOverride,
            multiVoice: curMulti,
            speakerCast: curCast,
            preferredPool: curPool
        )
        let targetKey = chunkKeyFor(chunk: chunk, model: curModel, voiceId: targetVoice)

        // 零解码延迟双播放器接管：即使带换人/换段自然气口停顿，也直接复用已预解码的播放器
        if clampedOffset == 0,
           preparedNextCacheKey == targetKey,
           let readyPlayer = preparedNextPlayer {
            let readyTimings = preparedNextTimings
            preparedNextPlayer = nil
            preparedNextCacheKey = nil
            preparedNextTimings = []
            _ = prefetchTasks.removeValue(forKey: targetKey)
            inFlightPrefetchKeys.remove(targetKey)
            isBuffering = false
            usingOfflineFallback = false
            fallbackReason = nil
            lastSpokenSpeaker = chunk.speakerName
            prefetchUpcomingChunks(
                after: chunkIdx,
                model: curModel,
                primary: curPrimary,
                dual: curDual,
                multi: curMulti,
                dialogue: curDialogue,
                cast: curCast,
                pool: curPool,
                isJa: isJa
            )
            if breathPauseMs <= 0 {
                startPreparedPlayer(readyPlayer, timings: readyTimings, chunk: chunk, initialOffset: 0)
            } else {
                playTask = Task { [weak self] in
                    try? await Task.sleep(for: .milliseconds(breathPauseMs))
                    guard let self, !Task.isCancelled, self.isActive, self.isPlaying, self.currentChunkIndex == chunkIdx else { return }
                    self.startPreparedPlayer(readyPlayer, timings: readyTimings, chunk: chunk, initialOffset: 0)
                }
            }
            return
        }

        isBuffering = true

        playTask = Task { [weak self] in
            guard let self else { return }
            let waitStart = Date()
            var fetched: TTSFetchedChunk? = nil
            var failReason: String? = nil

            if let existing = self.prefetchTasks.removeValue(forKey: targetKey) {
                self.inFlightPrefetchKeys.remove(targetKey)
                fetched = await existing.value
            }
            if fetched == nil, !Task.isCancelled {
                let res = await self.fetchChunkWithReason(chunk: chunk, model: curModel, voiceId: targetVoice, retries: 1)
                fetched = res.chunk
                failReason = res.reason
            }
            let waitedMs = Int(Date().timeIntervalSince(waitStart) * 1000.0)
            let remainingPauseMs = breathPauseMs - max(0, waitedMs)
            if remainingPauseMs > 0, !Task.isCancelled {
                try? await Task.sleep(for: .milliseconds(remainingPauseMs))
            }
            guard !Task.isCancelled, self.isActive, self.isPlaying, self.currentChunkIndex == chunkIdx else { return }
            self.isBuffering = false

            if let fetched, !fetched.data.isEmpty {
                self.usingOfflineFallback = false
                self.fallbackReason = nil
                self.lastSpokenSpeaker = chunk.speakerName
                self.playChunkAudio(fetched, chunk: chunk, initialOffset: clampedOffset)
                self.prefetchUpcomingChunks(
                    after: chunkIdx,
                    model: curModel,
                    primary: curPrimary,
                    dual: curDual,
                    multi: curMulti,
                    dialogue: curDialogue,
                    cast: curCast,
                    pool: curPool,
                    isJa: isJa
                )
            } else {
                self.usingOfflineFallback = true
                self.fallbackReason = failReason ?? "云端暂不可用"
                self.offlineSentenceIdx = clampedOffset
                self.speakOfflineChunkSentence(chunk: chunk, offset: clampedOffset)
            }
        }
    }

    private func prefetchUpcomingChunks(
        after chunkIdx: Int,
        model curModel: String,
        primary curPrimary: String,
        dual curDual: Bool,
        multi curMulti: Bool,
        dialogue curDialogue: String,
        cast curCast: [String: String],
        pool curPool: [String],
        isJa: Bool
    ) {
        let window = Self.prefetchWindowIndices(chunks: chunks, after: chunkIdx, rate: rate, isJapanese: isJa)
        guard !window.isEmpty else { return }

        let dir = BookLocalStore.shared.ttsCacheDir
        var windowKeys = Set<String>()
        var targets: [(idx: Int, chunk: TTSPlaybackChunk, voiceId: String, key: String, onDisk: Bool)] = []
        targets.reserveCapacity(window.count)

        for idx in window {
            let ck = chunks[idx]
            let vId = Self.resolveVoiceId(
                for: ck.role,
                model: curModel,
                primaryVoice: curPrimary,
                dualVoice: curDual,
                dialogueVoice: curDialogue,
                isJapanese: isJa,
                speakerName: ck.speakerName,
                voiceOverride: ck.voiceOverride,
                multiVoice: curMulti,
                speakerCast: curCast,
                preferredPool: curPool
            )
            let key = chunkKeyFor(chunk: ck, model: curModel, voiceId: vId)
            windowKeys.insert(key)
            let file = dir.appendingPathComponent("\(key).mp3")
            let onDisk = FileManager.default.fileExists(atPath: file.path)
            targets.append((idx: idx, chunk: ck, voiceId: vId, key: key, onDisk: onDisk))
        }

        // 不同角色对白互不依赖 continuation，放开 2 路流水线重叠网络/PyAV 与 GPU 推理；同角色续写仍严格等前块落盘。
        let isIroStream = isJa && (Self.usesIrodori(model: curModel, voiceId: curPrimary)
            || targets.contains { Self.usesIrodori(model: curModel, voiceId: $0.voiceId) })
        let maxConcurrent = isIroStream ? 2 : ((curModel == "edge-neural") ? 2 : 3)

        // 清理已播过或滑出窗口的旧任务，避免内存堆积
        for k in Array(prefetchTasks.keys) where !windowKeys.contains(k) {
            prefetchTasks.removeValue(forKey: k)?.cancel()
            inFlightPrefetchKeys.remove(k)
        }

        for (pos, item) in targets.enumerated() {
            if let existing = prefetchTasks[item.key] {
                // 若紧邻下一块已经下载完成但尚未预解码成播放器，立刻补预解码
                if pos == 0 && (preparedNextCacheKey != item.key || preparedNextPlayer == nil) && !inFlightPrefetchKeys.contains(item.key) {
                    Task { [weak self] in
                        guard let self, let fetched = await existing.value, !Task.isCancelled else { return }
                        self.prepareNextPlayerIfMatching(cacheKey: item.key, fetched: fetched)
                    }
                }
                continue
            }

            if isIroStream && pos > 0 && !item.chunk.continuationText.isEmpty {
                let prevItem = targets[pos - 1]
                if !prevItem.onDisk && inFlightPrefetchKeys.contains(prevItem.key) {
                    break
                }
            }

            if !item.onDisk && inFlightPrefetchKeys.count >= maxConcurrent {
                // 并发池已满：待在途任务任一完成后自动补位拉起后续块
                break
            }

            let isNet = !item.onDisk
            if isNet {
                inFlightPrefetchKeys.insert(item.key)
            }
            prefetchTasks[item.key] = Task { [weak self] in
                guard let self, !Task.isCancelled else {
                    _ = await MainActor.run { [weak self] in
                        self?.inFlightPrefetchKeys.remove(item.key)
                    }
                    return nil
                }
                defer {
                    if isNet {
                        self.inFlightPrefetchKeys.remove(item.key)
                    }
                    if self.isActive && self.isPlaying && !Task.isCancelled {
                        self.prefetchUpcomingChunks(
                            after: self.currentChunkIndex,
                            model: self.model,
                            primary: self.voiceId,
                            dual: self.dualVoice,
                            multi: self.multiVoice,
                            dialogue: self.dialogueVoiceId,
                            cast: self.speakerCast,
                            pool: self.life?.books.ttsDefaults.castPool ?? [],
                            isJa: self.isBookJapanese
                        )
                    }
                }
                let res = await self.fetchChunkWithReason(chunk: item.chunk, model: curModel, voiceId: item.voiceId, retries: 0)
                if let fetched = res.chunk, !Task.isCancelled {
                    self.prepareNextPlayerIfMatching(cacheKey: item.key, fetched: fetched)
                }
                return res.chunk
            }
        }
    }

    private func fetchChunkWithReason(
        chunk: TTSPlaybackChunk,
        model: String,
        voiceId: String,
        retries: Int
    ) async -> (chunk: TTSFetchedChunk?, reason: String?) {
        let sentTexts = chunk.sentences.map(\.spokenText)
        let key = chunkKeyFor(chunk: chunk, model: model, voiceId: voiceId)
        let isIro = Self.usesIrodori(model: model, voiceId: voiceId)
        let dir = BookLocalStore.shared.ttsCacheDir
        let file = dir.appendingPathComponent("\(key).mp3")
        let metaFile = dir.appendingPathComponent("\(key).timings.json")
        if let cached = try? Data(contentsOf: file), cached.count > 256 {
            let cachedTimings = (try? Data(contentsOf: metaFile))
                .flatMap { try? JSONDecoder().decode([TTSSentenceTiming].self, from: $0) } ?? []
            return (TTSFetchedChunk(data: cached, timings: cachedTimings), nil)
        }
        guard let life else { return (nil, "未连接服务器") }
        let bookId = activeBook?.id ?? session?.book.id ?? 0
        guard bookId > 0 else { return (nil, "未连接服务器") }

        var lastReason: String = "云端暂不可用"
        for attempt in 0...max(0, retries) {
            if Task.isCancelled { return (nil, nil) }
            do {
                let res = try await life.synthesizeBookTTSChunk(
                    bookId: bookId,
                    text: chunk.joinedText,
                    sentences: sentTexts,
                    lang: currentBookLangCode,
                    model: model,
                    referenceId: voiceId,
                    styleCaption: isIro ? chunk.styleCaption : "",
                    actingLevel: isIro ? chunk.actingLevel : nil,
                    role: isIro ? (chunk.role == .narration ? "narration" : "dialogue") : "",
                    continuationText: isIro ? chunk.continuationText : ""
                )
                guard res.data.count > 256 else {
                    lastReason = "音频为空"
                    continue
                }
                let timings: [TTSSentenceTiming] = res.timings.compactMap { pair in
                    guard pair.count == 2 else { return nil }
                    return TTSSentenceTiming(startMs: pair[0], endMs: pair[1])
                }
                let downgraded = isIro && res.provider != "irodori-v5"
                if !downgraded {
                    Task.detached(priority: .utility) {
                        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
                        try? res.data.write(to: file, options: .atomic)
                        if !timings.isEmpty, let encoded = try? JSONEncoder().encode(timings) {
                            try? encoded.write(to: metaFile, options: .atomic)
                        }
                        Self.pruneCacheIfNeeded(dir: dir, maxBytes: 384 * 1024 * 1024)
                    }
                }
                return (TTSFetchedChunk(data: res.data, timings: timings), nil)
            } catch is CancellationError {
                return (nil, nil)
            } catch {
                let ns = error as NSError
                if ns.domain == NSURLErrorDomain && ns.code == NSURLErrorCancelled {
                    return (nil, nil)
                }
                lastReason = Self.classifyFallbackReason(error)
                if attempt < retries && !Task.isCancelled {
                    try? await Task.sleep(for: .milliseconds(600))
                }
            }
        }
        return (nil, lastReason)
    }

    private func startPreparedPlayer(
        _ player: AVAudioPlayer,
        timings: [TTSSentenceTiming],
        chunk: TTSPlaybackChunk,
        initialOffset: Int
    ) {
        let activeRate = (slowReplayActive && slowReplayTargetIndex == chunk.startSentenceIndex + initialOffset)
            ? min(rate, 0.8) : rate
        player.rate = Float(activeRate)
        player.delegate = self

        let durMs = max(200, Int((player.duration * 1000.0).rounded()))
        if timings.count == chunk.sentences.count {
            activeChunkTimings = timings
        } else {
            activeChunkTimings = Self.weightedTimings(sentences: chunk.sentences.map(\.spokenText), totalMs: durMs)
        }

        audioPlayer = player
        if initialOffset > 0, activeChunkTimings.indices.contains(initialOffset) {
            let startSec = Double(activeChunkTimings[initialOffset].startMs) / 1000.0
            player.currentTime = min(max(0, startSec), max(0, player.duration - 0.05))
        }
        syncActiveSentence(chunk: chunk, offset: initialOffset)
        player.play()
        startProgressTracking()
    }

    private func playChunkAudio(_ fetched: TTSFetchedChunk, chunk: TTSPlaybackChunk, initialOffset: Int) {
        do {
            let player = try AVAudioPlayer(data: fetched.data)
            player.enableRate = true
            player.prepareToPlay()
            startPreparedPlayer(player, timings: fetched.timings, chunk: chunk, initialOffset: initialOffset)
        } catch {
            usingOfflineFallback = true
            fallbackReason = "音频解码失败"
            offlineSentenceIdx = initialOffset
            speakOfflineChunkSentence(chunk: chunk, offset: initialOffset)
        }
    }

    private var isReadingDetachedOrBackground: Bool {
        if session == nil || session?.book.id != activeBook?.id { return true }
        return UIApplication.shared.applicationState != .active
    }

    private func estimatedBookFraction() -> Double {
        let chFrac = totalSentences > 0 ? Double(currentIndex) / Double(max(1, totalSentences)) : 0
        if activeTotalChapters > 0 {
            let raw = (Double(activeChapterIndex) + chFrac) / Double(activeTotalChapters)
            return min(max(raw, 0), 0.999)
        }
        return activeBook?.reading.fraction ?? 0
    }

    private func tickBackgroundListening(forceFlush: Bool = false, syncBareCFI: Bool = false) {
        let now = Date()
        if isActive && isPlaying && isReadingDetachedOrBackground {
            if let last = bgListeningLastTick {
                let dt = now.timeIntervalSince(last)
                if dt > 0 && dt < 30 {
                    bgListeningAccumulated += dt
                }
            }
            bgListeningLastTick = now
        } else {
            bgListeningLastTick = nil
        }

        guard let life, let book = activeBook, book.id > 0 else { return }
        if (bgListeningAccumulated >= 25.0) || (forceFlush && (bgListeningAccumulated >= 3.0 || isReadingDetachedOrBackground)) {
            let secs = bgListeningAccumulated
            bgListeningAccumulated = 0
            guard secs >= 1.0 || syncBareCFI else { return }
            let chapterCFI: String
            if syncBareCFI && isReadingDetachedOrBackground && activeChapterIndex >= 0 {
                chapterCFI = book.isPDFFile ? "pdf:\(activeChapterIndex + 1)" : "epubcfi(/6/\((activeChapterIndex + 1) * 2))"
            } else {
                chapterCFI = ""
            }
            let pending = PendingBookProgress(
                bookId: book.id,
                cfi: chapterCFI,
                fraction: estimatedBookFraction(),
                chapterTitle: activeChapterTitle,
                chapterIndex: activeChapterIndex,
                pendingSeconds: secs,
                prefs: nil,
                updatedAt: now
            )
            life.reportBookProgress(pending)
        }
    }

    private func syncLiveActivity(force: Bool) {
        guard isActive, let book = activeBook else {
            ShuxiLiveActivityManager.shared.update(nil)
            return
        }
        let now = Date()
        if !force && now.timeIntervalSince(lastLiveIslandSyncAt) < 1.2 { return }
        lastLiveIslandSyncAt = now
        let speakerPrefix = (multiVoice && currentSpeaker != "旁白" && !currentSpeaker.isEmpty) ? "\(currentSpeaker) · " : ""
        let chapLabel = activeChapterTitle.isEmpty ? "第 \(activeChapterIndex + 1) 章" : activeChapterTitle
        let progress = totalSentences > 1 ? Double(currentIndex) / Double(totalSentences - 1) : 0
        ShuxiLiveActivityManager.shared.update(BookTTSLiveIslandSummary(
            bookId: book.id,
            bookTitle: book.displayTitle,
            subtitle: "\(speakerPrefix)\(chapLabel)",
            speaker: currentSpeaker,
            linePreview: currentText,
            isPlaying: isPlaying,
            progress: min(max(progress, 0.02), 1.0),
            deepLink: "shuxi://nowplaying"
        ))
    }

    private func startProgressTracking() {
        progressTask?.cancel()
        progressTask = Task { [weak self] in
            var bgTickCounter = 0
            while !Task.isCancelled {
                try? await Task.sleep(for: .milliseconds(90))
                guard let self, self.isActive, self.isPlaying,
                      let player = self.audioPlayer,
                      self.chunks.indices.contains(self.currentChunkIndex) else { continue }
                let ms = Int((player.currentTime * 1000.0).rounded())
                let off = Self.activeSentenceOffset(atMs: ms, timings: self.activeChunkTimings)
                if self.sentenceLoop && off > self.activeSentenceOffset {
                    self.replayCurrentSentence(slow: self.slowReplayActive)
                    continue
                }
                if off != self.activeSentenceOffset {
                    self.syncActiveSentence(chunk: self.chunks[self.currentChunkIndex], offset: off)
                    if let target = self.slowReplayTargetIndex, self.currentIndex != target {
                        self.slowReplayActive = false
                        self.slowReplayTargetIndex = nil
                        player.rate = Float(self.rate)
                        self.updateNowPlaying()
                    }
                }
                if self.activeChunkTimings.indices.contains(off) {
                    let timing = self.activeChunkTimings[off]
                    self.advanceSpeech(Double(ms - timing.startMs) / Double(max(1, timing.endMs - timing.startMs)))
                }
                bgTickCounter += 1
                if bgTickCounter >= 12 {
                    bgTickCounter = 0
                    self.tickBackgroundListening(forceFlush: false)
                }
            }
        }
    }

    private func speakOfflineChunkSentence(chunk: TTSPlaybackChunk, offset: Int) {
        guard chunk.sentences.indices.contains(offset) else {
            handleChunkCompleted()
            return
        }
        syncActiveSentence(chunk: chunk, offset: offset)
        playOfflineFallback(text: chunk.sentences[offset].spokenText)
    }

    private func playOfflineFallback(text: String) {
        let synth = fallbackSynth ?? AVSpeechSynthesizer()
        synth.delegate = self
        fallbackSynth = synth
        let utterance = AVSpeechUtterance(string: text)
        activeOfflineUtterance = utterance
        utterance.voice = AVSpeechSynthesisVoice(language: inferSpeechLocale(text))
        let effRate = slowReplayActive ? min(rate, 0.8) : rate
        utterance.rate = min(max(Float(0.48 * effRate), AVSpeechUtteranceMinimumSpeechRate), AVSpeechUtteranceMaximumSpeechRate)
        synth.speak(utterance)
        updateNowPlaying()
    }

    private func inferSpeechLocale(_ text: String) -> String {
        let hasKana = text.unicodeScalars.contains {
            let v = $0.value
            return (0x3041...0x3096).contains(v) || (0x309D...0x309F).contains(v)
                || (0x30A1...0x30FA).contains(v) || (0x30FD...0x30FF).contains(v)
                || (0xFF66...0xFF9F).contains(v)
        }
        if hasKana { return "ja-JP" }
        let ascii = text.unicodeScalars.filter { (0x41...0x5A).contains($0.value) || (0x61...0x7A).contains($0.value) }.count
        if ascii * 2 > max(1, text.count) { return "en-US" }
        if isBookJapanese { return "ja-JP" }
        return "zh-CN"
    }

    private func handleChunkCompleted() {
        if sentenceLoop && isActive && isPlaying {
            audioPlayer = nil
            replayCurrentSentence(slow: slowReplayActive)
            return
        }
        progressTask?.cancel()
        progressTask = nil
        audioPlayer = nil
        if slowReplayActive {
            slowReplayActive = false
            slowReplayTargetIndex = nil
        }
        guard isActive, isPlaying else { return }
        if currentChunkIndex + 1 < chunks.count {
            let prev = chunks[currentChunkIndex]
            let next = chunks[currentChunkIndex + 1]
            let pauseMs = prev.speakerName == next.speakerName ? Self.interChunkPauseMs(prev: prev, next: next) : speakerPauseMs
            currentChunkIndex += 1
            schedulePlayCurrentChunk(initialOffset: 0, breathPauseMs: pauseMs)
        } else if sleepAtChapterEnd {
            sleepAtChapterEnd = false
            pause()
        } else {
            Task { await advanceToNextChapter() }
        }
    }

    private func handleOfflineSentenceCompleted() {
        guard isActive, isPlaying, usingOfflineFallback else { return }
        if sentenceLoop {
            replayCurrentSentence(slow: slowReplayActive)
            return
        }
        if let target = slowReplayTargetIndex, currentIndex == target {
            slowReplayActive = false
            slowReplayTargetIndex = nil
        }
        if chunks.indices.contains(currentChunkIndex) {
            let chunk = chunks[currentChunkIndex]
            let nextOff = offlineSentenceIdx + 1
            if nextOff < chunk.sentences.count {
                offlineSentenceIdx = nextOff
                speakOfflineChunkSentence(chunk: chunk, offset: nextOff)
                return
            }
        }
        handleChunkCompleted()
    }

    private func advanceToNextChapter() async {
        await switchChapter(to: activeChapterIndex + 1, stepDirection: 1)
    }

    private func switchChapter(to targetIndex: Int, stepDirection: Int = 1) async {
        guard isActive, let book = activeBook else { return }
        sessionGeneration &+= 1
        let gen = sessionGeneration
        isBuffering = true
        errorMessage = nil
        cancelPrefetches()
        let step = stepDirection >= 0 ? 1 : -1

        // 1) 前台阅读器仍在场且打开的是同一本书：直接由阅读器切章，保持页码与高亮同步
        let canUseWebView = (UIApplication.shared.applicationState == .active)
            && session != nil
            && session?.book.id == book.id
            && !userTurnedAway

        if canUseWebView, let session {
            var candidateIdx = max(0, targetIndex)
            for attempt in 0..<16 {
                let moved: Bool
                if attempt == 0 && step > 0 && candidateIdx == activeChapterIndex + 1 {
                    moved = await session.controller.nextChapter()
                } else if attempt == 0 && step < 0 && candidateIdx == activeChapterIndex - 1 {
                    moved = await session.controller.prevChapter()
                } else {
                    moved = await session.controller.goToChapterIndex(candidateIdx)
                }
                if !moved || !isActive || gen != sessionGeneration || Task.isCancelled { break }
                try? await Task.sleep(for: .milliseconds(320))
                guard gen == sessionGeneration, !Task.isCancelled, isActive, activeBook?.id == book.id else { return }
                let list = await session.controller.getChapterSentences()
                guard gen == sessionGeneration, !Task.isCancelled, isActive, activeBook?.id == book.id else { return }
                if !list.isEmpty {
                    activeChapterIndex = session.currentChapterIndex
                    activeChapterTitle = session.displayChapter
                    sentences = list
                    sentencesSnapshot = list
                    totalSentences = list.count
                    currentIndex = 0
                    chapterSpeakers = []
                    sentenceSpeakers = [:]
                    sentenceEmotions = [:]
                    sentenceIrodoriLines = [:]
                    sentenceStyles = [:]
                    prefetchedNextChapterKey = nil
                    scriptMode = ""
                    await prepareOpeningScriptAndPlay(startingAt: 0)
                    syncLiveActivity(force: true)
                    return
                }
                let nextProbe = session.currentChapterIndex + step
                if nextProbe < 0 { break }
                candidateIdx = nextProbe
            }
        }

        // 2) 锁屏 / 后台 / 已退出阅读页：完全脱离 WebKit，优先服务端按章拉取，断网再走预缓存章节快照与本机 EPUB 流式直解
        var probeIdx = max(0, targetIndex)
        var loadedTitle = ""
        var bannerTitle: String? = nil
        var loadedSentences: [ReaderTTSSentence] = []
        var offlineScriptSnap: BookTTSScriptEnvelope? = nil

        for _ in 0..<16 {
            if probeIdx < 0 { break }
            if activeTotalChapters > 0 && probeIdx >= activeTotalChapters { break }
            if book.isPDFFile,
               let localURL = life?.books.local.localURL(for: book.id, ext: book.readerExt),
               FileManager.default.fileExists(atPath: localURL.path),
               let parsed = BookPDFHelper.extractPageSentences(url: localURL, pageIndex: probeIdx) {
                if parsed.totalChapters > 0 { activeTotalChapters = parsed.totalChapters }
                if !parsed.sentences.isEmpty {
                    loadedTitle = parsed.title
                    loadedSentences = parsed.sentences
                    break
                }
                if step > 0 && probeIdx + 1 >= parsed.totalChapters { break }
                if step < 0 && probeIdx == 0 { break }
                probeIdx += step
                continue
            }
            if let life, let env = await life.fetchBookTTSChapter(bookId: book.id, chapterIndex: probeIdx) {
                if env.totalChapters > 0 { activeTotalChapters = env.totalChapters }
                if !env.sentences.isEmpty {
                    loadedSentences = env.sentences.map {
                        ReaderTTSSentence(
                            id: $0.id, pIdx: $0.pIdx, start: $0.start, end: $0.end,
                            text: $0.text, spokenText: $0.spokenText, isDialogue: $0.isDialogue, visible: false
                        )
                    }
                    loadedTitle = Self.resolveSkippedChapterTitle(
                        returnedTitle: env.chapterTitle,
                        firstSentence: loadedSentences[0].text,
                        bannerTitle: step > 0 ? bannerTitle : nil,
                        chapterIndex: probeIdx
                    )
                    break
                }
                if step > 0 && Self.isMeaningfulChapterBanner(env.chapterTitle) {
                    bannerTitle = normalizeBookChapterTitle(env.chapterTitle)
                }
                if step > 0 && !env.hasNext { break }
                if step < 0 && probeIdx == 0 { break }
                probeIdx += step
                continue
            }
            if let snap = loadOfflineChapterSnapshot(bookId: book.id, chapterIndex: probeIdx),
               !snap.sentences.isEmpty {
                if snap.totalChapters > 0 { activeTotalChapters = snap.totalChapters }
                loadedTitle = snap.chapterTitle
                loadedSentences = snap.sentences.map {
                    ReaderTTSSentence(
                        id: $0.id, pIdx: $0.pIdx, start: $0.start, end: $0.end,
                        text: $0.text, spokenText: $0.spokenText, isDialogue: $0.isDialogue, visible: false
                    )
                }
                offlineScriptSnap = snap.script
                break
            }
            if let localURL = life?.books.local.localURL(for: book.id, ext: book.readerExt),
               FileManager.default.fileExists(atPath: localURL.path),
               let archive = BookEpubStreamArchive.open(fileURL: localURL),
               let parsed = archive.extractChapterSentences(chapterIndex: probeIdx) {
                if parsed.totalChapters > 0 { activeTotalChapters = parsed.totalChapters }
                if !parsed.sentences.isEmpty {
                    loadedTitle = parsed.title
                    loadedSentences = parsed.sentences
                    break
                }
                if step > 0 && probeIdx + 1 >= parsed.totalChapters { break }
                if step < 0 && probeIdx == 0 { break }
                probeIdx += step
                continue
            }
            break
        }

        guard gen == sessionGeneration, !Task.isCancelled, isActive, activeBook?.id == book.id else {
            return
        }
        guard !loadedSentences.isEmpty else {
            isBuffering = false
            pause()
            let doneMsg = step > 0 ? "本书已听完" : "已经是第一章"
            errorMessage = doneMsg
            life?.showNotice(doneMsg)
            return
        }
        activeChapterIndex = probeIdx
        let refined = Self.refineChapterTitle(current: loadedTitle, book: book, chapterIndex: probeIdx, localStore: life?.books.local)
        if !refined.isEmpty { activeChapterTitle = refined }
        sentences = loadedSentences
        sentencesSnapshot = loadedSentences
        totalSentences = loadedSentences.count
        currentIndex = 0
        chapterSpeakers = []
        sentenceSpeakers = [:]
        sentenceEmotions = [:]
        sentenceIrodoriLines = [:]
        sentenceStyles = [:]
        prefetchedNextChapterKey = nil
        scriptMode = ""
        tickBackgroundListening(forceFlush: true, syncBareCFI: true)
        if let offlineScriptSnap {
            applyScriptEnvelope(offlineScriptSnap, mergePartial: false)
            rebuildChunks(startingAt: 0)
            isPlaying = true
            schedulePlayCurrentChunk(initialOffset: 0)
        } else {
            await prepareOpeningScriptAndPlay(startingAt: 0)
        }
        syncLiveActivity(force: true)
    }

    // MARK: - 音频会话与锁屏播控

    private func configureAudioSession() {
        let audioSession = AVAudioSession.sharedInstance()
        try? audioSession.setCategory(.playback, mode: .spokenAudio, options: [.allowBluetoothA2DP])
        try? audioSession.setActive(true)
        if interruptionObserver == nil {
            interruptionObserver = NotificationCenter.default.addObserver(
                forName: AVAudioSession.interruptionNotification,
                object: nil,
                queue: .main
            ) { [weak self] note in
                guard let self,
                      let info = note.userInfo,
                      let rawType = info[AVAudioSessionInterruptionTypeKey] as? UInt,
                      let type = AVAudioSession.InterruptionType(rawValue: rawType) else { return }
                Task { @MainActor in
                    if type == .began {
                        if self.isPlaying { self.pause() }
                    } else if type == .ended,
                              let rawOpt = info[AVAudioSessionInterruptionOptionKey] as? UInt,
                              AVAudioSession.InterruptionOptions(rawValue: rawOpt).contains(.shouldResume) {
                        if self.isActive { self.resume() }
                    }
                }
            }
        }
        if routeObserver == nil {
            routeObserver = NotificationCenter.default.addObserver(
                forName: AVAudioSession.routeChangeNotification,
                object: nil,
                queue: .main
            ) { [weak self] note in
                guard let self,
                      let raw = note.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt,
                      AVAudioSession.RouteChangeReason(rawValue: raw) == .oldDeviceUnavailable else { return }
                Task { @MainActor in
                    if self.isPlaying { self.pause() }
                }
            }
        }
        if backgroundObserver == nil {
            backgroundObserver = NotificationCenter.default.addObserver(
                forName: UIApplication.didEnterBackgroundNotification,
                object: nil,
                queue: .main
            ) { [weak self] _ in
                Task { @MainActor in
                    guard let self, self.isActive else { return }
                    self.bgListeningLastTick = self.isPlaying ? Date() : nil
                    self.syncLiveActivity(force: true)
                }
            }
        }
        if foregroundObserver == nil {
            foregroundObserver = NotificationCenter.default.addObserver(
                forName: UIApplication.didBecomeActiveNotification,
                object: nil,
                queue: .main
            ) { [weak self] _ in
                Task { @MainActor in
                    guard let self, self.isActive else { return }
                    self.tickBackgroundListening(forceFlush: true)
                    self.syncLiveActivity(force: true)
                }
            }
        }
    }

    private func teardownObservers() {
        if let o = interruptionObserver { NotificationCenter.default.removeObserver(o); interruptionObserver = nil }
        if let o = routeObserver { NotificationCenter.default.removeObserver(o); routeObserver = nil }
        if let o = backgroundObserver { NotificationCenter.default.removeObserver(o); backgroundObserver = nil }
        if let o = foregroundObserver { NotificationCenter.default.removeObserver(o); foregroundObserver = nil }
    }

    private func configureRemoteCommands() {
        guard !remoteConfigured else { return }
        remoteConfigured = true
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
            Task { @MainActor in self?.prevSentence() }
            return .success
        }
        cc.skipBackwardCommand.isEnabled = true
        cc.skipBackwardCommand.preferredIntervals = [15]
        cc.skipBackwardCommand.addTarget { [weak self] event in
            let sec = (event as? MPSkipIntervalCommandEvent)?.interval ?? 15
            Task { @MainActor in self?.skip(seconds: -abs(sec)) }
            return .success
        }
        cc.skipForwardCommand.isEnabled = true
        cc.skipForwardCommand.preferredIntervals = [15]
        cc.skipForwardCommand.addTarget { [weak self] event in
            let sec = (event as? MPSkipIntervalCommandEvent)?.interval ?? 15
            Task { @MainActor in self?.skip(seconds: abs(sec)) }
            return .success
        }
        cc.changePlaybackPositionCommand.isEnabled = true
        cc.changePlaybackPositionCommand.addTarget { [weak self] event in
            guard let posEvent = event as? MPChangePlaybackPositionCommandEvent else { return .commandFailed }
            Task { @MainActor in self?.seekToEstimatedSecond(posEvent.positionTime) }
            return .success
        }
    }

    private func estimatedChapterTimings() -> (totalSeconds: Double, elapsedSeconds: Double) {
        guard !sentences.isEmpty else { return (1, 0) }
        let charsPerSec = (activeBookLang == "en" ? 15.0 : 5.2) * max(0.5, rate)
        var total: Double = 0
        var elapsed: Double = 0
        let safeCur = min(max(0, currentIndex), sentences.count - 1)
        for (i, s) in sentences.enumerated() {
            let dur = max(0.8, Double(max(1, s.text.count)) / charsPerSec)
            if i < safeCur { elapsed += dur }
            total += dur
        }
        return (max(1, total), min(total, elapsed))
    }

    private func seekToEstimatedSecond(_ targetSecond: TimeInterval) {
        guard isActive, !sentences.isEmpty else { return }
        let charsPerSec = (activeBookLang == "en" ? 15.0 : 5.2) * max(0.5, rate)
        var acc: Double = 0
        var chosen = sentences.count - 1
        for (i, s) in sentences.enumerated() {
            let dur = max(0.8, Double(max(1, s.text.count)) / charsPerSec)
            if acc + dur >= targetSecond {
                chosen = i
                break
            }
            acc += dur
        }
        jumpToSentence(index: chosen, scrollReader: true)
    }

    private func updateNowPlaying() {
        guard isActive else { return }
        let bookTitle = activeBook?.displayTitle ?? session?.book.displayTitle ?? "箱庭听书"
        let chapTitle = activeChapterTitle.isEmpty ? (session?.displayChapter ?? "") : activeChapterTitle
        let baseTitle = chapTitle.isEmpty ? bookTitle : chapTitle
        let speakerSuffix = (multiVoice && currentSpeaker != "旁白" && !currentSpeaker.isEmpty) ? " · \(currentSpeaker)" : ""
        let authors = activeBook?.authors ?? session?.book.authors ?? ""
        let timings = estimatedChapterTimings()
        var info: [String: Any] = [
            MPMediaItemPropertyTitle: baseTitle + speakerSuffix,
            MPMediaItemPropertyArtist: authors.isEmpty ? "箱庭听书" : authors,
            MPMediaItemPropertyAlbumTitle: bookTitle,
            MPNowPlayingInfoPropertyPlaybackRate: isPlaying ? (slowReplayActive ? min(rate, 0.8) : rate) : 0.0,
            MPMediaItemPropertyPlaybackDuration: timings.totalSeconds,
            MPNowPlayingInfoPropertyElapsedPlaybackTime: timings.elapsedSeconds,
        ]
        if let img = activeBookArtwork {
            info[MPMediaItemPropertyArtwork] = MPMediaItemArtwork(boundsSize: img.size) { _ in img }
        }
        MPNowPlayingInfoCenter.default().nowPlayingInfo = info
    }

    nonisolated static func cacheKey(text: String, model: String, voiceId: String) -> String {
        let raw = "\(model)|\(voiceId)|\(text)"
        let digest = SHA256.hash(data: Data(raw.utf8))
        return digest.map { String(format: "%02x", $0) }.joined()
    }

    nonisolated static func chunkCacheKey(
        text: String,
        sentences: [String],
        model: String,
        voiceId: String,
        pronRev: Int = 0,
        bookId: Int = 0,
        pronDigest: String = "",
        actingLevel: Int? = nil,
        styleCaption: String = ""
    ) -> String {
        let joinedSents = sentences.joined(separator: "\u{1f}")
        let pKey = pronDigest.isEmpty ? "\(pronRev)" : pronDigest
        let actPart = actingLevel.map { "|a\($0)" } ?? ""
        let stylePart = styleCaption.isEmpty ? "" : "|s\(styleCaption)"
        let raw = "v9|b\(bookId)|\(pKey)|\(model)|\(voiceId)\(actPart)\(stylePart)|\(joinedSents)|\(text)"
        let digest = SHA256.hash(data: Data(raw.utf8))
        return digest.map { String(format: "%02x", $0) }.joined()
    }

    /// 块间自然气口停顿：音频首尾已带 ~115ms 呼吸保护，块间仅补轻量节奏（同段 80ms、跨段 260ms、换角色 130~140ms）。
    nonisolated static func interChunkPauseMs(prev: TTSPlaybackChunk, next: TTSPlaybackChunk) -> Int {
        if prev.speakerName != next.speakerName || prev.role != next.role {
            return (prev.role == .dialogue && next.role == .dialogue) ? 140 : 130
        }
        if let prevP = prev.sentences.last?.pIdx, let nextP = next.sentences.first?.pIdx, prevP != nextP {
            return prev.role == .narration ? 260 : 160
        }
        return prev.role == .narration ? 80 : 0
    }

    /// 时长驱动的预缓存滑窗：短对话超前 8 块、长旁白覆盖约 48 秒缓冲，消除连续对白切换卡顿。
    nonisolated static func prefetchWindowIndices(
        chunks: [TTSPlaybackChunk],
        after chunkIdx: Int,
        rate: Double = 1.0,
        isJapanese: Bool = true,
        minChunks: Int = 3,
        maxChunks: Int = 8,
        targetSeconds: Double = 48.0
    ) -> [Int] {
        guard chunkIdx + 1 < chunks.count else { return [] }
        let charsPerSec = (isJapanese ? 5.2 : 4.6) * max(0.75, rate)
        var out: [Int] = []
        var bufferedSec = 0.0
        for step in 1...maxChunks {
            let idx = chunkIdx + step
            guard chunks.indices.contains(idx) else { break }
            out.append(idx)
            bufferedSec += Double(max(12, chunks[idx].joinedText.count)) / charsPerSec
            if out.count >= minChunks && bufferedSec >= targetSeconds {
                break
            }
        }
        return out
    }

    // MARK: - 多角色本地启发分角、整段合并与时间轴纯算法

    nonisolated static func classifySentenceRoles(_ sentences: [ReaderTTSSentence]) -> [TTSVoiceRole] {
        var roles: [TTSVoiceRole] = []
        roles.reserveCapacity(sentences.count)
        var openDepth = 0
        var lastPIdx: Int? = nil
        let openers: Set<Character> = ["「", "『", "“"]
        let closers: Set<Character> = ["」", "』", "”"]

        for s in sentences {
            if lastPIdx != s.pIdx {
                openDepth = 0
                lastPIdx = s.pIdx
            }
            if s.isDialogue {
                roles.append(.dialogue)
                continue
            }
            let trimmed = s.text.trimmingCharacters(in: .whitespacesAndNewlines)
            let enteredInQuote = openDepth > 0
            let startsWithQuote = trimmed.first.map { openers.contains($0) } ?? false

            var quotedChars = 0
            var totalChars = 0
            for ch in trimmed {
                if openers.contains(ch) {
                    openDepth += 1
                    continue
                }
                if closers.contains(ch) {
                    openDepth = max(0, openDepth - 1)
                    continue
                }
                totalChars += 1
                if openDepth > 0 {
                    quotedChars += 1
                }
            }
            let mostlyQuoted = totalChars > 0 && Double(quotedChars) / Double(totalChars) >= 0.45
            let isDialogue = enteredInQuote || startsWithQuote || mostlyQuoted
            roles.append(isDialogue ? .dialogue : .narration)
        }
        return roles
    }

    /// 离线或服务端分角尚未回包时的零延迟本地分角：连续不同段落的对白自动交替「角色 A / 角色 B」，避免把两人对话粘成同一声线。
    nonisolated static func localHeuristicSpeakerMap(
        sentences: [ReaderTTSSentence],
        roles: [TTSVoiceRole]
    ) -> [Int: String] {
        var out: [Int: String] = [:]
        out.reserveCapacity(sentences.count)
        var turnIndex = 0
        var lastDialoguePIdx: Int? = nil
        for (i, s) in sentences.enumerated() {
            let role = roles.indices.contains(i) ? roles[i] : .narration
            if role == .narration {
                out[s.id] = "旁白"
                continue
            }
            if let prevP = lastDialoguePIdx, prevP != s.pIdx {
                turnIndex += 1
            }
            lastDialoguePIdx = s.pIdx
            out[s.id] = (turnIndex % 2 == 0) ? "角色 A" : "角色 B"
        }
        return out
    }

    nonisolated static func classifyFallbackReason(_ error: Error) -> String {
        if case let LifeFailure.http(code, msg) = error {
            let lower = msg.lowercased()
            if code == 402 || lower.contains("402") || lower.contains("credit") || lower.contains("balance") {
                return "额度不足"
            }
            if code == 429 || lower.contains("429") || lower.contains("rate") {
                return "请求过频"
            }
            if code == 401 || code == 403 {
                return "登录已失效"
            }
            if code == 524 || code == 504 || lower.contains("timeout") {
                return "云端超时"
            }
            return "云端 \(code)"
        }
        let ns = error as NSError
        if ns.domain == NSURLErrorDomain {
            switch ns.code {
            case NSURLErrorNotConnectedToInternet, NSURLErrorDataNotAllowed:
                return "无网络"
            case NSURLErrorTimedOut:
                return "连接超时"
            default:
                return "网络波动"
            }
        }
        return "离线兜底"
    }

    nonisolated private static let genericDirectorStyles: Set<String> = [
        "落ち着いた自然な朗読調",
        "自然で表現豊かな会話口調",
    ]

    nonisolated private static let irodoriEventTags: Set<String> = [
        "pause", "soft inhalation", "quick inhalation", "sharp gasp",
        "soft breathy sigh", "breathy sigh", "breathy exhale",
        "soft breathy chuckle", "soft breathy giggle", "chuckle", "giggle", "sigh", "gasp",
    ]

    nonisolated static func sentenceMoodBucket(iroLine: String?, styleCap: String?, emo: String?) -> String {
        let line = iroLine ?? ""
        let style = styleCap ?? ""
        let e = (emo ?? "").lowercased()
        if line.range(of: "<whisper>", options: .caseInsensitive) != nil || e == "whispering" {
            return "whisper"
        }
        var tag = ""
        if let regex = try? NSRegularExpression(pattern: "\\[([a-z][a-z,\\-\\s]{2,56})\\]") {
            let ns = line as NSString
            for match in regex.matches(in: line, range: NSRange(location: 0, length: ns.length)) {
                let inner = ns.substring(with: match.range(at: 1))
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                    .lowercased()
                    .replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
                if !irodoriEventTags.contains(inner) {
                    tag = inner
                    break
                }
            }
        }
        let probe = "\(tag) \(e)"
        if probe.contains("whisper") || probe.contains("hushed") || probe.contains("secret")
            || style.contains("ささや") || style.contains("小声") { return "whisper" }
        if ["fluster", "sharp", "stern", "forceful", "angry", "annoy", "urgent", "frustrat", "exasperat", "nervous", "hesitant", "panic", "anxious"].contains(where: { probe.contains($0) })
            || line.contains("<forceful>")
            || ["焦", "慌て", "鋭く", "強く", "怒"].contains(where: { style.contains($0) }) { return "tense" }
        if ["playful", "teasing", "amused", "cheerful", "animated", "excited", "lively", "wry", "dry", "bright", "laugh"].contains(where: { probe.contains($0) })
            || ["軽快", "ツッコミ", "楽し", "元気", "呆れ"].contains(where: { style.contains($0) }) { return "bright" }
        if ["melanchol", "sad", "weary", "lonely", "somber", "wistful", "sorrow", "sigh"].contains(where: { probe.contains($0) })
            || ["切な", "寂し", "沈ん", "ため息"].contains(where: { style.contains($0) }) { return "sad" }
        if ["warm", "gentle", "tender", "soft", "affection", "fond", "relieved", "soothing"].contains(where: { probe.contains($0) })
            || ["優しい", "穏やか", "温か"].contains(where: { style.contains($0) }) { return "warm" }
        if ["calm", "measured", "flat", "deadpan", "neutral", "quiet", "reflective", "steady"].contains(where: { probe.contains($0) })
            || ["落ち着いた", "淡々"].contains(where: { style.contains($0) }) { return "calm" }
        return ""
    }

    nonisolated static func isEmotionShiftSplit(prevMood: String, nextMood: String, curChars: Int) -> Bool {
        guard !prevMood.isEmpty, !nextMood.isEmpty, prevMood != nextMood, curChars >= 65 else { return false }
        let mild = (prevMood == "calm" && nextMood == "warm") || (prevMood == "warm" && nextMood == "calm")
        return mild ? curChars >= 140 : true
    }

    nonisolated static func buildChunks(
        sentences: [ReaderTTSSentence],
        startingAt startIdx: Int,
        model: String = "s3-pro-free",
        narratorVoice: String = "",
        dualVoice: Bool,
        multiVoice: Bool = false,
        sentenceSpeakers: [Int: String] = [:],
        speakerCast: [String: String] = [:],
        emotionTags: Bool = false,
        sentenceEmotions: [Int: String] = [:],
        sentenceIrodoriLines: [Int: String] = [:],
        sentenceStyles: [Int: String] = [:],
        narrationLevel: Int = 2, dialogueLevel: Int = 3,
        firstChunkMaxChars: Int = 150,
        maxChars: Int = 240,
        maxSentences: Int = 6
    ) -> [TTSPlaybackChunk] {
        guard !sentences.isEmpty else { return [] }
        let safeStart = min(max(0, startIdx), sentences.count - 1)
        let splitByRole = dualVoice || multiVoice
        let roles = splitByRole ? classifySentenceRoles(sentences) : Array(repeating: TTSVoiceRole.narration, count: sentences.count)
        let heuristic = multiVoice ? localHeuristicSpeakerMap(sentences: sentences, roles: roles) : [:]

        func speakerFor(_ idx: Int) -> String {
            let s = sentences[idx]
            if multiVoice {
                if let explicit = sentenceSpeakers[s.id], !explicit.isEmpty { return explicit }
                return heuristic[s.id] ?? (roles[idx] == .dialogue ? "角色 A" : "旁白")
            }
            return (dualVoice && roles[idx] == .dialogue) ? "对话" : "旁白"
        }

        func roleFor(_ idx: Int, speaker: String) -> TTSVoiceRole {
            if !splitByRole { return .narration }
            return roles[idx]
        }

        func moodFor(_ s: ReaderTTSSentence) -> String {
            Self.sentenceMoodBucket(iroLine: sentenceIrodoriLines[s.id], styleCap: sentenceStyles[s.id], emo: sentenceEmotions[s.id])
        }

        func usesDirectorFor(speaker: String) -> Bool {
            let ov = (speaker != "旁白" && multiVoice) ? speakerCast[speaker] : nil
            let eff = (ov?.isEmpty == false) ? ov! : narratorVoice
            return Self.usesIrodori(model: model, voiceId: eff) && emotionTags && (narrationLevel > 0 || dialogueLevel > 0)
        }

        var out: [TTSPlaybackChunk] = []
        var cur: [ReaderTTSSentence] = []
        var curStartIdx = safeStart
        var curSpeaker = speakerFor(safeStart)
        var curRole = roleFor(safeStart, speaker: curSpeaker)
        var curChars = 0
        var curMood = ""

        func flush() {
            guard !cur.isEmpty else { return }
            let overrideVoice = (curSpeaker != "旁白" && multiVoice) ? speakerCast[curSpeaker] : nil
            let effectiveVoice = (overrideVoice?.isEmpty == false) ? overrideVoice! : narratorVoice
            let useDirector = Self.usesIrodori(model: model, voiceId: effectiveVoice) && emotionTags && (narrationLevel > 0 || dialogueLevel > 0)
            let pickedStyle: String = {
                guard useDirector else { return "" }
                var fallback = ""
                for sent in cur {
                    let st = (sentenceStyles[sent.id] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                    if st.isEmpty { continue }
                    if fallback.isEmpty { fallback = st }
                    if !Self.genericDirectorStyles.contains(st) { return st }
                }
                return fallback
            }()
            let prevChunk = out.last
            let contText: String = {
                guard useDirector, let prev = prevChunk,
                      prev.speakerName == curSpeaker,
                      (curSpeaker != "旁白" || prev.role == curRole),
                      curChars >= 20 else { return "" }
                let prevPlain = prev.sentences.map(\.spokenText).joined()
                return String(prevPlain.suffix(240))
            }()
            out.append(TTSPlaybackChunk(
                sentences: cur,
                startSentenceIndex: curStartIdx,
                role: curRole,
                speakerName: curSpeaker,
                voiceOverride: (overrideVoice?.isEmpty == false) ? overrideVoice : nil,
                joinedText: joinChunkText(
                    cur,
                    emotionTags: emotionTags,
                    useDirector: useDirector,
                    sentenceEmotions: sentenceEmotions,
                    sentenceIrodoriLines: sentenceIrodoriLines,
                    narrationLevel: narrationLevel, dialogueLevel: dialogueLevel
                ),
                styleCaption: pickedStyle,
                actingLevel: emotionTags ? (curRole == .narration ? narrationLevel : dialogueLevel) : 0,
                continuationText: contText
            ))
            cur.removeAll(keepingCapacity: true)
            curChars = 0
            curMood = ""
        }

        for i in safeStart..<sentences.count {
            let s = sentences[i]
            let speaker = speakerFor(i)
            let role = roleFor(i, speaker: speaker)
            let sMood = moodFor(s)
            if cur.isEmpty {
                cur = [s]
                curStartIdx = i
                curSpeaker = speaker
                curRole = role
                curChars = s.spokenText.count
                curMood = sMood
                continue
            }
            let prev = cur.last!
            let limit = out.isEmpty ? firstChunkMaxChars : maxChars
            let speakerChanged = splitByRole && (role != curRole || (multiVoice && speaker != curSpeaker))
            let crossedParaLongEnough = (s.pIdx != prev.pIdx) && (curChars >= min(140, limit - 20))
            let moodTurn = usesDirectorFor(speaker: curSpeaker) && Self.isEmotionShiftSplit(prevMood: curMood, nextMood: sMood, curChars: curChars)
            let tooLong = (curChars + s.spokenText.count > limit) || (cur.count >= maxSentences)

            if speakerChanged || crossedParaLongEnough || moodTurn || tooLong {
                flush()
                cur = [s]
                curStartIdx = i
                curSpeaker = speaker
                curRole = role
                curChars = s.spokenText.count
                curMood = sMood
            } else {
                cur.append(s)
                curChars += s.spokenText.count
                if curMood.isEmpty && !sMood.isEmpty { curMood = sMood }
            }
        }
        flush()
        return out
    }

    nonisolated private static func joinChunkText(
        _ sentences: [ReaderTTSSentence],
        emotionTags: Bool = false,
        useDirector: Bool = false,
        sentenceEmotions: [Int: String],
        sentenceIrodoriLines: [Int: String] = [:],
        narrationLevel: Int, dialogueLevel: Int
    ) -> String {
        guard let first = sentences.first else { return "" }
        func spokenWithEmotion(_ s: ReaderTTSSentence) -> String {
            let level = s.isDialogue ? dialogueLevel : narrationLevel
            if useDirector, level > 0,
               let dirLine = sentenceIrodoriLines[s.id]?.trimmingCharacters(in: .whitespacesAndNewlines),
               !dirLine.isEmpty {
                return dirLine
            }
            guard emotionTags,
                  let tag = sentenceEmotions[s.id]?.trimmingCharacters(in: .whitespacesAndNewlines),
                  !tag.isEmpty else {
                return s.spokenText
            }
            let minimum = tag == "soft" ? 1 : (["angry", "laughing", "excited"].contains(tag) ? 3 : 2)
            guard level >= minimum else { return s.spokenText }
            return "[\(tag)] \(s.spokenText)"
        }
        var out = spokenWithEmotion(first)
        var prevPIdx = first.pIdx
        for s in sentences.dropFirst() {
            let piece = spokenWithEmotion(s)
            if s.pIdx != prevPIdx {
                out += "\n" + piece
            } else if let lastScalar = out.unicodeScalars.last, let nextScalar = piece.unicodeScalars.first,
                      lastScalar.isASCII && nextScalar.isASCII {
                out += " " + piece
            } else {
                out += piece
            }
            prevPIdx = s.pIdx
        }
        return out
    }

    nonisolated static func resolveVoiceId(
        for role: TTSVoiceRole,
        model: String,
        primaryVoice: String,
        dualVoice: Bool,
        dialogueVoice: String,
        isJapanese: Bool,
        speakerName: String = "旁白",
        voiceOverride: String? = nil,
        multiVoice: Bool = false,
        speakerCast: [String: String] = [:],
        preferredPool: [String] = []
    ) -> String {
        let isEdge = (model == "edge-neural")
        if isEdge {
            let primary = primaryVoice.hasSuffix("Neural")
                ? primaryVoice
                : (isJapanese ? "ja-JP-NanamiNeural" : "zh-CN-XiaoxiaoNeural")
            guard (multiVoice || dualVoice) && role == .dialogue else { return primary }
            if multiVoice {
                let mapped = voiceOverride ?? speakerCast[speakerName] ?? ""
                if mapped.hasSuffix("Neural") { return mapped }
                let edgeCandidates: [String] = primary.hasPrefix("ja-")
                    ? ["ja-JP-KeitaNeural", "ja-JP-NanamiNeural"]
                    : (primary.hasPrefix("zh-")
                        ? ["zh-CN-YunxiNeural", "zh-CN-XiaoyiNeural", "zh-CN-YunjianNeural", "zh-CN-XiaoxiaoNeural"]
                        : ["en-US-AvaMultilingualNeural"])
                let pool = edgeCandidates.filter { $0 != primary }
                if !pool.isEmpty {
                    let h = abs(speakerName.unicodeScalars.reduce(0) { ($0 &* 31) &+ Int($1.value) })
                    return pool[h % pool.count]
                }
            }
            if dialogueVoice.hasSuffix("Neural") { return dialogueVoice }
            if primary.hasPrefix("ja-") {
                return primary == "ja-JP-KeitaNeural" ? "ja-JP-NanamiNeural" : "ja-JP-KeitaNeural"
            }
            if primary.hasPrefix("zh-") {
                return primary == "zh-CN-YunxiNeural" ? "zh-CN-XiaoyiNeural" : "zh-CN-YunxiNeural"
            }
            return "en-US-AvaMultilingualNeural"
        } else {
            let primary = primaryVoice.hasSuffix("Neural") ? "" : primaryVoice
            // 若多角色剧本把某段视角旁白/内心想法明确归属给具体角色（如「安達」），优先使用该角色原配声线
            if multiVoice && speakerName != "旁白" {
                let mapped = voiceOverride ?? speakerCast[speakerName] ?? ""
                if !mapped.isEmpty && !mapped.hasSuffix("Neural") { return mapped }
            }
            guard (multiVoice || dualVoice) && role == .dialogue else { return primary }
            if multiVoice {
                let mapped = voiceOverride ?? speakerCast[speakerName] ?? ""
                if !mapped.isEmpty && !mapped.hasSuffix("Neural") { return mapped }
                let defaultPool: [String] = isJapanese
                    ? (Self.usesIrodori(model: model, voiceId: primary)
                        ? [
                            "irodori:sup_female_young",
                            "irodori:sup_male_teen",
                            "irodori:sup_female_gentle",
                            "irodori:sup_male_calm",
                        ]
                        : [
                            "ccdb58867c584a329a38a7bf44243b73", // 伊地知虹夏
                            "297a6fd278df47c3b9da9bfdf55ac89a", // さとる Satoru
                            "fb8007507aee4f568cba0fc10c8faa7d", // 早見沙織
                            "45c5d3723c9c42f598e4776dcfd5f02d", // 落ち着いた男性
                            "5a7a3dec0d9c415db57e9a7ce2ecee51", // 芙莉莲
                            "d738c70d206149e69f8e3b6fc8af9d96", // じん Jin
                        ])
                    : [
                        "c5c17c9709384ba9a4b294662a2af0b1", // 千早爱音
                        "e3eadb0f35df4c4b98cf0e4e1c6b302a", // 沉稳青年男声
                        "79b9954c15f24deeab2319ec5f44f3b0", // 流萤
                        "6fc59d2b56cf402eb572934114c8d8aa", // 平稳叙事男声
                        "181b18271bb744088eadc12be37ab637", // 达妮娅
                    ]
                let customValid = preferredPool.filter { !$0.isEmpty && !$0.hasSuffix("Neural") && $0 != primary }
                let pool = (!customValid.isEmpty ? customValid : []) + defaultPool.filter { $0 != primary && !customValid.contains($0) }
                if !pool.isEmpty {
                    let h = abs(speakerName.unicodeScalars.reduce(0) { ($0 &* 31) &+ Int($1.value) })
                    return pool[h % pool.count]
                }
            }
            if !dialogueVoice.isEmpty && !dialogueVoice.hasSuffix("Neural") {
                return dialogueVoice
            }
            let jaAnime = "ccdb58867c584a329a38a7bf44243b73"
            let jaAlt = "5a7a3dec0d9c415db57e9a7ce2ecee51"
            let zhAnime = "c5c17c9709384ba9a4b294662a2af0b1"
            let zhAlt = "79b9954c15f24deeab2319ec5f44f3b0"
            if isJapanese {
                return primary == jaAnime ? jaAlt : jaAnime
            }
            return primary == zhAnime ? zhAlt : zhAnime
        }
    }

    nonisolated static func weightedTimings(sentences: [String], totalMs: Int) -> [TTSSentenceTiming] {
        guard !sentences.isEmpty else { return [] }
        let dur = max(1, totalMs)
        if sentences.count == 1 { return [TTSSentenceTiming(startMs: 0, endMs: dur)] }
        let weights = sentences.map { max(1.0, Double($0.count)) }
        let sum = weights.reduce(0, +)
        var out: [TTSSentenceTiming] = []
        var acc = 0.0
        var prev = 0
        for (i, w) in weights.enumerated() {
            acc += w
            let end = (i == weights.count - 1) ? dur : min(dur, max(prev, Int((Double(dur) * acc / sum).rounded())))
            out.append(TTSSentenceTiming(startMs: prev, endMs: end))
            prev = end
        }
        return out
    }

    nonisolated static func activeSentenceOffset(atMs ms: Int, timings: [TTSSentenceTiming]) -> Int {
        guard !timings.isEmpty else { return 0 }
        for (i, t) in timings.enumerated() {
            if ms < t.endMs { return i }
        }
        return timings.count - 1
    }

    nonisolated private static func pruneCacheIfNeeded(dir: URL, maxBytes: Int64) {
        let fm = FileManager.default
        guard let urls = try? fm.contentsOfDirectory(at: dir, includingPropertiesForKeys: [.fileSizeKey, .contentModificationDateKey]) else { return }
        var items: [(URL, Int64, Date)] = []
        var total: Int64 = 0
        for u in urls where u.pathExtension == "mp3" {
            let rv = try? u.resourceValues(forKeys: [.fileSizeKey, .contentModificationDateKey])
            let sz = Int64(rv?.fileSize ?? 0)
            let dt = rv?.contentModificationDate ?? .distantPast
            items.append((u, sz, dt))
            total += sz
        }
        guard total > maxBytes else { return }
        items.sort { $0.2 < $1.2 }
        let target = Int64(Double(maxBytes) * 0.8)
        for (u, sz, _) in items where total > target {
            try? fm.removeItem(at: u)
            try? fm.removeItem(at: u.deletingPathExtension().appendingPathExtension("timings.json"))
            total -= sz
        }
    }
}

extension BookTTSPlayer: AVAudioPlayerDelegate {
    nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        Task { @MainActor in
            guard self.audioPlayer === player else { return }
            self.handleChunkCompleted()
        }
    }
}

extension BookTTSPlayer: AVSpeechSynthesizerDelegate {
    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, willSpeakRangeOfSpeechString range: NSRange, utterance: AVSpeechUtterance) {
        let text = utterance.speechString
        let fraction = Double(range.location) / Double(max(1, text.utf16.count))
        Task { @MainActor [weak self] in
            guard let self, self.usingOfflineFallback, self.isPlaying, self.currentSentence?.spokenText == text else { return }
            self.advanceSpeech(fraction)
        }
    }

    nonisolated func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer, didFinish utterance: AVSpeechUtterance) {
        Task { @MainActor in
            guard self.activeOfflineUtterance === utterance else { return }
            self.activeOfflineUtterance = nil
            self.handleOfflineSentenceCompleted()
        }
    }
}

#if DEBUG
extension BookTTSPlayer {
    @MainActor
    func installDebugPreviewState(
        book: LibraryBook,
        chapterIndex: Int,
        chapterTitle: String,
        sentences sents: [ReaderTTSSentence],
        currentIndex idx: Int,
        speakers: [Int: String],
        emotions: [Int: String]
    ) {
        activeBook = book
        activeChapterIndex = chapterIndex
        activeChapterTitle = chapterTitle
        sentences = sents
        sentencesSnapshot = sents
        totalSentences = sents.count
        currentIndex = min(max(0, idx), max(0, sents.count - 1))
        sentenceSpeakers = speakers
        sentenceEmotions = emotions
        if sents.indices.contains(currentIndex) {
            let sid = sents[currentIndex].id
            currentText = sents[currentIndex].text
            currentSpeaker = speakers[sid] ?? "旁白"
            currentRole = sents[currentIndex].isDialogue ? .dialogue : .narration
        }
        isActive = true
        isPlaying = false
        isBuffering = false
    }
}
#endif
