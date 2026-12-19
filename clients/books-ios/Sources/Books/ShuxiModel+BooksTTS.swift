import Foundation
import UIKit

@MainActor
extension ShuxiModel {
    // MARK: - Fish Audio 听书接口

    func fetchTTSVoices() async {
        guard let client else {
            if books.ttsVoices.isEmpty { books.ttsVoices = BookTTSVoice.builtinPresets }
            if books.edgeTTSVoices.isEmpty { books.edgeTTSVoices = BookTTSVoice.edgePresets }
            return
        }
        if let env = try? await client.get("api/books/tts/voices", as: BookTTSVoicesEnvelope.self, owner: true) {
            books.ttsModels = env.models.isEmpty ? ["s3-pro-free", "s2.1-pro-free", "edge-neural"] : env.models
            if !env.voices.isEmpty {
                books.ttsVoices = env.voices
            }
            if !env.edgeVoices.isEmpty {
                books.edgeTTSVoices = env.edgeVoices
            }
            books.ttsDefaults = env.defaults
            if let encoded = try? JSONEncoder().encode(env.defaults) {
                UserDefaults.standard.set(encoded, forKey: "hk.books.tts_defaults.v1")
            }
        } else if let raw = UserDefaults.standard.data(forKey: "hk.books.tts_defaults.v1"),
                  let cached = try? JSONDecoder().decode(BookTTSDefaults.self, from: raw) {
            books.ttsDefaults = cached
        }
    }

    func saveTTSDefaults(
        lang: String = "",
        profile: BookTTSLangProfile? = nil,
        castPool: [String]? = nil
    ) async -> BookTTSDefaults? {
        guard let client else { return nil }
        var body: [String: Any] = [:]
        if !lang.isEmpty, let profile {
            body["lang"] = lang
            body["profile"] = profile.jsonObject
        }
        if let castPool {
            body["cast_pool"] = castPool
        }
        guard !body.isEmpty else { return books.ttsDefaults }
        if let env = try? await client.post("api/books/tts/defaults", json: body, as: BookTTSDefaultsEnvelope.self, owner: true) {
            books.ttsDefaults = env.defaults
            if let encoded = try? JSONEncoder().encode(env.defaults) {
                UserDefaults.standard.set(encoded, forKey: "hk.books.tts_defaults.v1")
            }
            return env.defaults
        }
        return nil
    }

    func fetchBookTTSScript(
        bookId: Int,
        chapterIndex: Int,
        lang: String,
        model: String,
        narratorVoice: String,
        sentences: [ReaderTTSSentence],
        refresh: Bool = false,
        windowOnly: Bool = false,
        focusStartId: Int? = nil
    ) async -> BookTTSScriptEnvelope? {
        guard let client, bookId > 0 else { return nil }
        let sPayload: [[String: Any]] = sentences.prefix(1200).map { s in
            [
                "id": s.id,
                "p_idx": s.pIdx,
                "text": String(s.text.prefix(400)),
                "is_dialogue": s.isDialogue,
            ]
        }
        var body: [String: Any] = [
            "chapter_index": chapterIndex,
            "lang": lang,
            "model": model,
            "narrator_voice": narratorVoice,
            "sentences": sPayload,
            "refresh": refresh,
            "window_only": windowOnly,
        ]
        if let focusStartId { body["focus_start_id"] = focusStartId }
        return try? await client.post(
            "api/books/\(bookId)/tts/script",
            json: body,
            as: BookTTSScriptEnvelope.self,
            owner: true
        )
    }

    func fetchBookTTSPrepareStatus(bookId: Int) async -> BookTTSPrepareStatus? {
        guard let client, bookId > 0 else { return nil }
        return try? await client.get("api/books/\(bookId)/tts/prepare", as: BookTTSPrepareStatus.self, owner: true)
    }

    func triggerBookTTSPrepare(bookId: Int, priorityChapter: Int) async -> BookTTSPrepareStatus? {
        guard let client, bookId > 0 else { return nil }
        let body: [String: Any] = [
            "priority_chapter": max(0, priorityChapter),
            "force_voices": false,
            "force_script": false,
        ]
        return try? await client.post("api/books/\(bookId)/tts/prepare", json: body, as: BookTTSPrepareStatus.self, owner: true)
    }

    func fetchTTSPronunciations(bookId: Int? = nil) async -> [BookTTSPronunciationRule] {
        guard let client else { return books.ttsPronunciations }
        let path = bookId.map { "api/books/tts/pronunciations?book_id=\($0)" } ?? "api/books/tts/pronunciations"
        if let env = try? await client.get(path, as: BookTTSPronunciationsEnvelope.self, owner: true) {
            books.ttsPronunciations = env.rules
            return env.rules
        }
        return books.ttsPronunciations
    }

    func saveTTSPronunciation(
        source: String,
        reading: String,
        scope: String = "book",
        bookId: Int? = nil,
        lang: String = "auto"
    ) async -> (ok: Bool, error: String?) {
        guard let client else { return (false, "尚未连接到箱庭服务器") }
        var body: [String: Any] = [
            "action": "add",
            "source": source,
            "reading": reading,
            "scope": scope,
            "lang": lang,
        ]
        if let bookId { body["book_id"] = bookId }
        do {
            let env = try await client.post("api/books/tts/pronunciations", json: body, as: BookTTSPronunciationsEnvelope.self, owner: true)
            books.ttsPronunciations = env.rules
            books.ttsPronunciationRevision &+= 1
            return (true, nil)
        } catch {
            return (false, error.localizedDescription)
        }
    }

    func deleteTTSPronunciation(ruleId: String, bookId: Int? = nil) async -> Bool {
        guard let client else { return false }
        var body: [String: Any] = ["action": "delete", "id": ruleId]
        if let bookId { body["book_id"] = bookId }
        if let env = try? await client.post("api/books/tts/pronunciations", json: body, as: BookTTSPronunciationsEnvelope.self, owner: true) {
            books.ttsPronunciations = env.rules
            books.ttsPronunciationRevision &+= 1
            return true
        }
        return false
    }

    func updateBookTTSCast(
        bookId: Int,
        model: String,
        speaker: String = "",
        voiceId: String = "",
        reset: Bool = false
    ) async -> BookTTSCastEnvelope? {
        guard let client, bookId > 0 else { return nil }
        let body: [String: Any] = [
            "model": model,
            "speaker": speaker,
            "voice_id": voiceId,
            "reset": reset,
        ]
        return try? await client.post(
            "api/books/\(bookId)/tts/cast",
            json: body,
            as: BookTTSCastEnvelope.self,
            owner: true
        )
    }

    func fetchBookTTSChapter(bookId: Int, chapterIndex: Int) async -> BookTTSChapterEnvelope? {
        guard let client, bookId > 0 else { return nil }
        return try? await client.get(
            "api/books/\(bookId)/tts/chapter?chapter=\(max(0, chapterIndex))",
            as: BookTTSChapterEnvelope.self,
            owner: true
        )
    }

    func fetchTTSCatalog(query: String = "", lang: String = "ja", tag: String = "anime") async throws -> [BookTTSVoice] {
        guard let client else { throw LifeFailure.notConfigured }
        var parts = ["limit=20"]
        if !lang.isEmpty { parts.append("lang=\(lang)") }
        if !tag.isEmpty { parts.append("tag=\(tag)") }
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        if !q.isEmpty, let enc = q.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            parts.append("q=\(enc)")
        }
        let env = try await client.get("api/books/tts/catalog?\(parts.joined(separator: "&"))", as: BookTTSCatalogEnvelope.self, owner: true)
        return env.voices
    }

    func addTTSVoice(
        name: String,
        referenceId: String,
        lang: String = "ja",
        description: String = "",
        sampleAudio: String = ""
    ) async -> (ok: Bool, resolvedId: String, error: String?) {
        let extracted = Self.extractFishVoiceID(referenceId)
        guard !extracted.isEmpty else { return (false, "", "请填写有效的 Fish Audio 音色 ID 或链接") }
        guard let client else { return (false, "", "尚未连接到箱庭服务器") }
        do {
            let env = try await client.post(
                "api/books/tts/voices",
                json: [
                    "action": "add",
                    "name": name,
                    "reference_id": extracted,
                    "lang": lang,
                    "description": description,
                    "sample_audio": sampleAudio,
                ],
                as: BookTTSVoicesEnvelope.self,
                owner: true
            )
            if !env.voices.isEmpty {
                books.ttsVoices = env.voices
            }
            return (true, extracted, nil)
        } catch {
            return (false, "", error.localizedDescription)
        }
    }

    nonisolated static func extractFishVoiceID(_ raw: String) -> String {
        let s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !s.isEmpty else { return "" }
        if let regex = try? NSRegularExpression(pattern: #"(?:fish\.audio/(?:m|model)/|^)([0-9a-fA-F]{32})(?:[/?#]|$)"#),
           let m = regex.firstMatch(in: s, range: NSRange(s.startIndex..., in: s)),
           let r = Range(m.range(at: 1), in: s) {
            return String(s[r]).lowercased()
        }
        return String(s.prefix(120))
    }

    func deleteTTSVoice(referenceId: String) async -> Bool {
        guard let client else { return false }
        if let env = try? await client.post(
            "api/books/tts/voices",
            json: ["action": "delete", "reference_id": referenceId],
            as: BookTTSVoicesEnvelope.self,
            owner: true
        ) {
            books.ttsVoices = env.voices
            return true
        }
        return false
    }

    func synthesizeBookTTSChunk(
        bookId: Int,
        text: String,
        sentences: [String] = [],
        lang: String = "",
        model: String,
        referenceId: String,
        styleCaption: String = "",
        actingLevel: Int? = nil,
        role: String = "",
        continuationText: String = ""
    ) async throws -> (data: Data, durationMs: Int, timings: [[Int]], provider: String) {
        guard let client else { throw LifeFailure.notConfigured }
        var body: [String: Any] = ["text": text, "model": model]
        if !referenceId.isEmpty { body["reference_id"] = referenceId }
        if !sentences.isEmpty { body["sentences"] = sentences }
        if !lang.isEmpty { body["lang"] = lang }
        if !styleCaption.isEmpty { body["style_caption"] = styleCaption }
        if let actingLevel { body["acting_level"] = actingLevel }
        if !role.isEmpty { body["role"] = role }
        if !continuationText.isEmpty { body["continuation_text"] = continuationText }
        let res = try await client.postDataWithHeaders(
            "api/books/\(max(1, bookId))/tts/synthesize",
            json: body,
            owner: true,
            accept: "audio/mpeg"
        )
        let durMs = Int(res.headers["x-tts-duration-ms"] ?? "") ?? 0
        let provider = res.headers["x-tts-provider"] ?? (model == "edge-neural" ? "edge-neural" : "fish-audio")
        var timings: [[Int]] = []
        if let raw = res.headers["x-tts-timings"],
           let rawData = raw.data(using: .utf8),
           let decoded = try? JSONSerialization.jsonObject(with: rawData) as? [[Int]] {
            timings = decoded
        }
        return (res.data, durMs, timings, provider)
    }

    func fetchTTSPreview(path: String) async throws -> Data {
        guard let client else { throw LifeFailure.notConfigured }
        let clean = path.hasPrefix("/") ? String(path.dropFirst()) : path
        return try await client.getData(clean, owner: true)
    }

    func synthesizeBookTTS(bookId: Int, text: String, model: String, referenceId: String) async throws -> Data {
        try await synthesizeBookTTSChunk(bookId: bookId, text: text, model: model, referenceId: referenceId).data
    }

    /// 听书优先免 WebKit 秒起播：直连服务端章节句表、离线快照或本机 EPUB/TXT 流式解析，0.3 秒即可开播。
    @discardableResult
    func startHeadlessListening(
        book: LibraryBook,
        chapterIndex: Int? = nil,
        startSentence: Int = 0,
        preloadedChapter: BookTTSChapterEnvelope? = nil,
        presentDramaStage: Bool = true
    ) async -> Bool {
        let player = books.ttsPlayer
        if player.isActive, player.activeBook?.id == book.id,
           chapterIndex == nil || chapterIndex == player.activeChapterIndex,
           !player.sentencesSnapshot.isEmpty {
            if !player.isPlaying { player.togglePlayPause() }
            if presentDramaStage { self.presentDramaStage() }
            return true
        }

        let localEnv = localBookReading(book)
        let remote = await remoteBookReading(book)
        let savedPrefs = remote?.state.prefs ?? localEnv.state.prefs
        let pendingProg = books.local.pendingProgress()[book.id]
        let pendingChapter = pendingProg?.chapterIndex
            ?? (book.isPDFFile
                ? pendingProg.flatMap { BookPDFHelper.pageFromCFI($0.cfi) }.map { max(0, $0 - 1) }
                : BookReadingState.epubSpineIndex(fromCFI: pendingProg?.cfi))
        let remoteCFI = remote?.state.cfi ?? ""
        let localCFI = localEnv.state.cfi
        let activeCFI = !remoteCFI.isEmpty ? remoteCFI : (!localCFI.isEmpty ? localCFI : book.reading.cfi)
        let pdfCfiPage = book.isPDFFile
            ? BookPDFHelper.pageFromCFI(activeCFI).map { max(0, $0 - 1) }
            : nil
        let epubCfiChapter = book.isPDFFile ? nil : BookReadingState.epubSpineIndex(fromCFI: activeCFI)
        let savedChapter = pendingChapter
            ?? pdfCfiPage
            ?? epubCfiChapter
            ?? remote?.state.currentChapterIndex
            ?? localEnv.state.currentChapterIndex
        var targetIdx = max(0, chapterIndex ?? savedChapter ?? 0)
        var chapTitle = book.reading.chapterTitle
        var totalChapters = 0
        var list: [ReaderTTSSentence] = []
        var offlineScript: BookTTSScriptEnvelope? = nil

        if let preloadedChapter, !preloadedChapter.sentences.isEmpty {
            targetIdx = preloadedChapter.chapterIndex
            chapTitle = preloadedChapter.chapterTitle
            totalChapters = preloadedChapter.totalChapters
            list = preloadedChapter.sentences.map {
                ReaderTTSSentence(id: $0.id, pIdx: $0.pIdx, start: $0.start, end: $0.end,
                                  text: $0.text, spokenText: $0.spokenText, isDialogue: $0.isDialogue, visible: false)
            }
        } else if book.isPDFFile {
            let localURL: URL? = books.local.isDownloaded(bookId: book.id, ext: book.readerExt)
                ? books.local.localURL(for: book.id, ext: book.readerExt)
                : (try? await ensureBookLocal(book))
            if let localURL {
                for _ in 0..<24 {
                    guard let parsed = BookPDFHelper.extractPageSentences(url: localURL, pageIndex: targetIdx) else { break }
                    if parsed.totalChapters > 0 { totalChapters = parsed.totalChapters }
                    if !parsed.sentences.isEmpty {
                        chapTitle = parsed.title
                        list = parsed.sentences
                        break
                    }
                    if targetIdx + 1 >= parsed.totalChapters { break }
                    targetIdx += 1
                }
            }
        } else {
            // 轻小说封面+彩插+目录常占 8～12 个空白 spine，最多顺延 24 章跳过纯图前导页；保留被跳过的有意义扉页真章名。
            var bannerTitle: String? = nil
            for _ in 0..<24 {
                if let env = await fetchBookTTSChapter(bookId: book.id, chapterIndex: targetIdx) {
                    if env.totalChapters > 0 { totalChapters = env.totalChapters }
                    if !env.sentences.isEmpty {
                        list = env.sentences.map {
                            ReaderTTSSentence(id: $0.id, pIdx: $0.pIdx, start: $0.start, end: $0.end,
                                              text: $0.text, spokenText: $0.spokenText, isDialogue: $0.isDialogue, visible: false)
                        }
                        chapTitle = BookTTSPlayer.resolveSkippedChapterTitle(
                            returnedTitle: env.chapterTitle,
                            firstSentence: list[0].text,
                            bannerTitle: bannerTitle,
                            chapterIndex: targetIdx
                        )
                        break
                    }
                    if BookTTSPlayer.isMeaningfulChapterBanner(env.chapterTitle) {
                        bannerTitle = normalizeBookChapterTitle(env.chapterTitle)
                    }
                    if !env.hasNext { break }
                    targetIdx += 1
                    continue
                }
                if let seed = player.offlineChapterSeed(bookId: book.id, chapterIndex: targetIdx) {
                    chapTitle = seed.title
                    totalChapters = seed.totalChapters
                    list = seed.sentences
                    offlineScript = seed.script
                    break
                }
                if books.local.isDownloaded(bookId: book.id, ext: book.readerExt) {
                    let localURL = books.local.localURL(for: book.id, ext: book.readerExt)
                    if let archive = BookEpubStreamArchive.open(fileURL: localURL),
                       let parsed = archive.extractChapterSentences(chapterIndex: targetIdx) {
                        if parsed.totalChapters > 0 { totalChapters = parsed.totalChapters }
                        if !parsed.sentences.isEmpty {
                            chapTitle = parsed.title
                            list = parsed.sentences
                            break
                        }
                        if targetIdx + 1 >= parsed.totalChapters { break }
                        targetIdx += 1
                        continue
                    }
                }
                break
            }
        }

        if list.isEmpty {
            // 兜底：若为 PDF 或特殊格式仍保留打开原文阅读器能力
            books.activeReader = book
            return false
        }
        chapTitle = BookTTSPlayer.refineChapterTitle(
            current: chapTitle,
            book: book,
            chapterIndex: targetIdx,
            localStore: books.local
        )
        await player.startHeadless(
            book: book,
            chapterIndex: targetIdx,
            chapterTitle: chapTitle,
            totalChapters: totalChapters,
            sentences: list,
            startingAt: startSentence,
            prefs: savedPrefs,
            offlineScript: offlineScript,
            life: self
        )
        if player.isActive && presentDramaStage { self.presentDramaStage() }
        return player.isActive
    }
}
