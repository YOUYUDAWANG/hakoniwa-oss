import Foundation

/// Mac 端完整的听书服务端接口（与 iOS `ShuxiModel+BooksTTS.swift` 共享同一后端协议，
/// 不依赖 UIKit；覆盖多角色台本、角色配音表、发音词典、音色目录与收藏、试听与合成）。
@MainActor
extension ShuxiModel {
    func fetchTTSVoices() async {
        guard let client else {
            if books.ttsVoices.isEmpty { books.ttsVoices = BookTTSVoice.builtinPresets }
            if books.edgeTTSVoices.isEmpty { books.edgeTTSVoices = BookTTSVoice.edgePresets }
            return
        }
        if let env = try? await client.get("api/books/tts/voices", as: BookTTSVoicesEnvelope.self, owner: true) {
            books.ttsModels = env.models.isEmpty ? ["irodori-v5", "s3-pro-free", "s2.1-pro-free", "edge-neural"] : env.models
            if !env.voices.isEmpty { books.ttsVoices = env.voices }
            if !env.edgeVoices.isEmpty { books.edgeTTSVoices = env.edgeVoices }
            books.ttsDefaults = env.defaults
            if let encoded = try? JSONEncoder().encode(env.defaults) {
                UserDefaults.standard.set(encoded, forKey: "hk.books.tts_defaults.v1")
            }
        } else if let raw = UserDefaults.standard.data(forKey: "hk.books.tts_defaults.v1"),
                  let cached = try? JSONDecoder().decode(BookTTSDefaults.self, from: raw) {
            books.ttsDefaults = cached
        }
        if books.ttsVoices.isEmpty { books.ttsVoices = BookTTSVoice.builtinPresets }
        if books.edgeTTSVoices.isEmpty { books.edgeTTSVoices = BookTTSVoice.edgePresets }
    }

    @discardableResult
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

    func fetchBookTTSPrepareStatus(bookId: Int) async -> BookTTSPrepareStatus? {
        guard let client, bookId > 0 else { return nil }
        return try? await client.get("api/books/\(bookId)/tts/prepare", as: BookTTSPrepareStatus.self, owner: true)
    }

    @discardableResult
    func triggerBookTTSPrepare(bookId: Int, priorityChapter: Int) async -> BookTTSPrepareStatus? {
        guard let client, bookId > 0 else { return nil }
        let body: [String: Any] = [
            "priority_chapter": max(0, priorityChapter),
            "force_voices": false,
            "force_script": false,
        ]
        return try? await client.post("api/books/\(bookId)/tts/prepare", json: body, as: BookTTSPrepareStatus.self, owner: true)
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

    func fetchTTSCatalog(query: String = "", lang: String = "ja", tag: String = "anime") async throws -> [BookTTSVoice] {
        guard let client else { throw LifeFailure.notConfigured }
        var parts = ["limit=24"]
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
            if !env.voices.isEmpty { books.ttsVoices = env.voices }
            return (true, extracted, nil)
        } catch {
            return (false, "", error.localizedDescription)
        }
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

    func fetchTTSPreview(path: String) async throws -> Data {
        guard let client else { throw LifeFailure.notConfigured }
        let clean = path.hasPrefix("/") ? String(path.dropFirst()) : path
        return try await client.getData(clean, owner: true)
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
}
