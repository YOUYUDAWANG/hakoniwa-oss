#if !os(watchOS)
import Foundation

enum QuickShareOutcome: Equatable {
    case deliveredToChat
    case fallbackToIngest
    case recordedReceipt
}

struct SharedReceiptDraft: Codable, Equatable {
    var book: String
    var merchant: String
    var amount: Double
    var currency: String
    var direction: String
    var category: String
    var onDate: String
    var note: String
}

struct SharedReceiptEnvelope: Decodable {
    let ok: Bool?
    let draft: SharedReceiptDraft
}

enum QuickShareError: LocalizedError, Equatable {
    case emptyContent
    case missingCredentials
    case invalidServer
    case authRejected(Int)
    case httpFailed(Int, String)

    var errorDescription: String? {
        switch self {
        case .emptyContent:
            return "还没有可分享的内容"
        case .missingCredentials:
            return "请先打开「箱庭」填写 API key 或用通行密钥登录"
        case .invalidServer:
            return "箱庭服务器地址格式不正确"
        case let .authRejected(code):
            return "登录状态已失效（\(code)）"
        case let .httpFailed(code, msg):
            return msg.isEmpty ? "发送失败（\(code)）" : "发送失败（\(code)）：\(msg)"
        }
    }
}

struct QuickShareDraft: Equatable {
    var note: String = ""
    var sharedText: String = ""
    var sharedURL: String = ""
    var pageTitle: String = ""
    var imagesJPEG: [Data] = []

    var isEmpty: Bool {
        note.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && sharedText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && sharedURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && imagesJPEG.isEmpty
    }

    func buildCombinedText(includeImageFallbackLabel: Bool = false) -> String {
        var parts: [String] = []
        let n = note.trimmingCharacters(in: .whitespacesAndNewlines)
        let title = pageTitle.trimmingCharacters(in: .whitespacesAndNewlines)
        let txt = sharedText.trimmingCharacters(in: .whitespacesAndNewlines)
        let u = sharedURL.trimmingCharacters(in: .whitespacesAndNewlines)

        if !n.isEmpty { parts.append(n) }
        if !title.isEmpty && title != txt && title != u { parts.append(title) }
        if !txt.isEmpty && txt != u { parts.append(txt) }
        if !u.isEmpty && !parts.contains(where: { $0.contains(u) }) { parts.append(u) }
        if parts.isEmpty && includeImageFallbackLabel && !imagesJPEG.isEmpty {
            parts.append("从手机分享了 \(imagesJPEG.count) 张图片")
        }
        return parts.joined(separator: "\n")
    }
}

struct QuickShareIngestBody: Encodable, Equatable {
    struct Payload: Encodable, Equatable {
        let text: String
        let url: String?
    }
    let source: String
    let kind: String
    let urgency: String
    let payload: Payload
}

/// 分享扩展核心投递器：优先走本人会话 `/api/chat/bubble`，无会话或 401/403 自动降级 `/api/ingest`。
final class SharedQuickShareService {
    private let session: URLSession

    init(session: URLSession? = nil) {
        if let session {
            self.session = session
        } else {
            let cfg = URLSessionConfiguration.ephemeral
            cfg.timeoutIntervalForRequest = 25
            cfg.httpShouldSetCookies = false
            self.session = URLSession(configuration: cfg)
        }
    }

    func deliver(_ draft: QuickShareDraft, credentials: SharedCredentials) async throws -> QuickShareOutcome {
        guard !draft.isEmpty else { throw QuickShareError.emptyContent }
        guard let baseURL = Self.validatedBaseURL(credentials.normalizedServer) else {
            throw QuickShareError.invalidServer
        }
        let origin = Self.originString(from: baseURL)

        if credentials.hasSession, let token = credentials.sessionToken?.trimmingCharacters(in: .whitespacesAndNewlines) {
            do {
                try await sendViaChat(draft, baseURL: baseURL, origin: origin, sessionToken: token)
                return .deliveredToChat
            } catch let QuickShareError.authRejected(code) {
                if credentials.hasAPIKey {
                    try await sendViaIngest(draft, baseURL: baseURL, apiKey: credentials.apiKey)
                    return .fallbackToIngest
                }
                throw QuickShareError.authRejected(code)
            }
        }

        guard credentials.hasAPIKey else {
            throw QuickShareError.missingCredentials
        }
        try await sendViaIngest(draft, baseURL: baseURL, apiKey: credentials.apiKey)
        return .fallbackToIngest
    }

    private func sendViaChat(_ draft: QuickShareDraft, baseURL: URL, origin: String, sessionToken: String) async throws {
        var fileIDs: [String] = []
        for (idx, jpeg) in draft.imagesJPEG.prefix(4).enumerated() {
            let name = draft.imagesJPEG.count == 1 ? "share.jpg" : "share_\(idx + 1).jpg"
            let uploadURL = Self.endpoint(baseURL, path: "api/chat/files?name=\(name)")
            var req = URLRequest(url: uploadURL)
            req.httpMethod = "POST"
            req.setValue("hk_session=\(sessionToken)", forHTTPHeaderField: "Cookie")
            req.setValue(origin, forHTTPHeaderField: "Origin")
            req.setValue("image/jpeg", forHTTPHeaderField: "Content-Type")
            req.setValue("application/json", forHTTPHeaderField: "Accept")
            req.setValue("箱庭/0.2 (iPhone Share)", forHTTPHeaderField: "User-Agent")
            req.httpBody = jpeg

            let (data, resp) = try await session.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if code == 401 || code == 403 { throw QuickShareError.authRejected(code) }
            guard (200..<300).contains(code) else {
                throw QuickShareError.httpFailed(code, String(decoding: data.prefix(160), as: UTF8.self))
            }
            if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let fileObj = obj["file"] as? [String: Any],
               let id = fileObj["id"] as? String, !id.isEmpty {
                fileIDs.append(id)
            }
        }

        let text = draft.buildCombinedText(includeImageFallbackLabel: false)
        let bubbleURL = Self.endpoint(baseURL, path: "api/chat/bubble")
        var req = URLRequest(url: bubbleURL)
        req.httpMethod = "POST"
        req.setValue("hk_session=\(sessionToken)", forHTTPHeaderField: "Cookie")
        req.setValue(origin, forHTTPHeaderField: "Origin")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
        req.setValue("箱庭/0.2 (iPhone Share)", forHTTPHeaderField: "User-Agent")
        req.httpBody = try JSONSerialization.data(withJSONObject: [
            "text": text,
            "file_ids": fileIDs,
        ])

        let (bytes, resp) = try await session.bytes(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        if code == 401 || code == 403 {
            bytes.task.cancel()
            throw QuickShareError.authRejected(code)
        }
        guard (200..<300).contains(code) else {
            var errData = Data()
            for try await b in bytes.prefix(256) { errData.append(b) }
            throw QuickShareError.httpFailed(code, String(decoding: errData, as: UTF8.self))
        }

        // 读取 SSE 流：收到 start 或 done 事件即代表服务端已落库并唤醒虹夏；收到 error 必须显式抛错，绝不假报送达
        var currentEvent = ""
        for try await line in bytes.lines {
            let trimmed = line.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.hasPrefix("event:") {
                currentEvent = trimmed.dropFirst(6).trimmingCharacters(in: .whitespaces)
                if currentEvent == "start" || currentEvent == "done" {
                    bytes.task.cancel()
                    return
                }
            } else if trimmed.hasPrefix("data:") {
                let payloadText = trimmed.dropFirst(5).trimmingCharacters(in: .whitespaces)
                if currentEvent == "error" {
                    bytes.task.cancel()
                    var msg = payloadText
                    if let d = payloadText.data(using: .utf8),
                       let obj = try? JSONSerialization.jsonObject(with: d) as? [String: Any],
                       let detail = obj["detail"] as? String ?? obj["error"] as? String {
                        msg = detail
                    }
                    throw QuickShareError.httpFailed(500, msg.isEmpty ? "本轮回复未能完成" : msg)
                }
                if currentEvent == "start" || currentEvent == "done" {
                    bytes.task.cancel()
                    return
                }
            }
        }
    }

    private func sendViaIngest(_ draft: QuickShareDraft, baseURL: URL, apiKey: String) async throws {
        let cleanKey = apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanKey.isEmpty else { throw QuickShareError.missingCredentials }
        let urlText = draft.sharedURL.trimmingCharacters(in: .whitespacesAndNewlines)
        let combined = draft.buildCombinedText(includeImageFallbackLabel: true)
        let body = QuickShareIngestBody(
            source: "shortcut",
            kind: "note",
            urgency: "quiet",
            payload: .init(
                text: combined,
                url: urlText.isEmpty ? nil : urlText
            )
        )
        var req = URLRequest(url: Self.endpoint(baseURL, path: "api/ingest"))
        req.httpMethod = "POST"
        req.setValue("Bearer \(cleanKey)", forHTTPHeaderField: "Authorization")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("箱庭/0.2 (iPhone Share)", forHTTPHeaderField: "User-Agent")
        req.httpBody = try JSONEncoder().encode(body)

        let (data, resp) = try await session.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else {
            throw QuickShareError.httpFailed(code, String(decoding: data.prefix(160), as: UTF8.self))
        }
    }

    func parseReceipt(jpeg: Data, defaultBook: String = "个人收支", hint: String = "", credentials: SharedCredentials) async throws -> SharedReceiptDraft {
        guard let baseURL = Self.validatedBaseURL(credentials.normalizedServer) else {
            throw QuickShareError.invalidServer
        }
        guard credentials.hasSession, let token = credentials.sessionToken?.trimmingCharacters(in: .whitespacesAndNewlines) else {
            throw QuickShareError.missingCredentials
        }
        let origin = Self.originString(from: baseURL)
        var req = URLRequest(url: Self.endpoint(baseURL, path: "api/finance/parse-receipt"))
        req.httpMethod = "POST"
        req.setValue("hk_session=\(token)", forHTTPHeaderField: "Cookie")
        req.setValue(origin, forHTTPHeaderField: "Origin")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        req.setValue("箱庭/0.3 (iPhone Share)", forHTTPHeaderField: "User-Agent")
        req.httpBody = try JSONSerialization.data(withJSONObject: [
            "image_base64": jpeg.base64EncodedString(),
            "default_book": defaultBook,
            "hint": hint,
        ])
        let (data, resp) = try await session.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        if code == 401 || code == 403 { throw QuickShareError.authRejected(code) }
        guard (200..<300).contains(code) else {
            var detail = String(decoding: data.prefix(160), as: UTF8.self)
            if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let msg = obj["detail"] as? String ?? obj["error"] as? String {
                detail = msg
            }
            throw QuickShareError.httpFailed(code, detail)
        }
        let dec = JSONDecoder()
        dec.keyDecodingStrategy = .convertFromSnakeCase
        return try dec.decode(SharedReceiptEnvelope.self, from: data).draft
    }

    func saveReceiptDraft(_ draft: SharedReceiptDraft, credentials: SharedCredentials) async throws {
        guard let baseURL = Self.validatedBaseURL(credentials.normalizedServer) else {
            throw QuickShareError.invalidServer
        }
        guard credentials.hasSession, let token = credentials.sessionToken?.trimmingCharacters(in: .whitespacesAndNewlines) else {
            throw QuickShareError.missingCredentials
        }
        let origin = Self.originString(from: baseURL)
        var req = URLRequest(url: Self.endpoint(baseURL, path: "api/c/transactions"))
        req.httpMethod = "POST"
        req.setValue("hk_session=\(token)", forHTTPHeaderField: "Cookie")
        req.setValue(origin, forHTTPHeaderField: "Origin")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        req.setValue("箱庭/0.3 (iPhone Share)", forHTTPHeaderField: "User-Agent")
        req.httpBody = try JSONSerialization.data(withJSONObject: [
            "book": draft.book,
            "merchant": draft.merchant,
            "amount": draft.amount,
            "currency": draft.currency,
            "direction": draft.direction,
            "category": draft.category,
            "on_date": draft.onDate,
            "note": draft.note,
            "void_reason": "",
        ])
        let (data, resp) = try await session.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        if code == 401 || code == 403 { throw QuickShareError.authRejected(code) }
        guard (200..<300).contains(code) else {
            throw QuickShareError.httpFailed(code, String(decoding: data.prefix(160), as: UTF8.self))
        }
    }

    func uploadBookFile(fileURL: URL, filename: String, credentials: SharedCredentials) async throws {
        guard let baseURL = Self.validatedBaseURL(credentials.normalizedServer) else {
            throw QuickShareError.invalidServer
        }
        guard credentials.hasSession, let token = credentials.sessionToken?.trimmingCharacters(in: .whitespacesAndNewlines) else {
            throw QuickShareError.missingCredentials
        }
        let origin = Self.originString(from: baseURL)
        let boundary = "HakoniwaShare-\(UUID().uuidString)"
        let cleanName = filename
            .replacingOccurrences(of: "\\", with: "_")
            .replacingOccurrences(of: "\r", with: "_")
            .replacingOccurrences(of: "\n", with: "_")
            .replacingOccurrences(of: "\"", with: "_")
        let bodyFile = FileManager.default.temporaryDirectory.appendingPathComponent("share-book-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: bodyFile) }
        let header = "--\(boundary)\r\nContent-Disposition: form-data; name=\"file\"; filename=\"\(cleanName)\"\r\nContent-Type: application/octet-stream\r\n\r\n"
        try Data(header.utf8).write(to: bodyFile)
        let input = try FileHandle(forReadingFrom: fileURL)
        defer { try? input.close() }
        let output = try FileHandle(forWritingTo: bodyFile)
        defer { try? output.close() }
        try output.seekToEnd()
        while let chunk = try input.read(upToCount: 512 * 1024), !chunk.isEmpty {
            try output.write(contentsOf: chunk)
        }
        try output.write(contentsOf: Data("\r\n--\(boundary)--\r\n".utf8))

        var req = URLRequest(url: Self.endpoint(baseURL, path: "api/books/upload"))
        req.httpMethod = "POST"
        req.timeoutInterval = 180
        req.setValue("hk_session=\(token)", forHTTPHeaderField: "Cookie")
        req.setValue(origin, forHTTPHeaderField: "Origin")
        req.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        req.setValue("箱庭/0.3 (iPhone Share)", forHTTPHeaderField: "User-Agent")

        let (data, resp) = try await session.upload(for: req, fromFile: bodyFile)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        if code == 401 || code == 403 { throw QuickShareError.authRejected(code) }
        guard (200..<300).contains(code) else {
            throw QuickShareError.httpFailed(code, String(decoding: data.prefix(160), as: UTF8.self))
        }
    }

    static func validatedBaseURL(_ raw: String) -> URL? {
        guard let url = URL(string: raw),
              url.scheme == "https" || url.host == "localhost" || url.host == "127.0.0.1" else {
            return nil
        }
        return url
    }

    static func originString(from server: URL) -> String {
        var parts = URLComponents(url: server, resolvingAgainstBaseURL: false)
        parts?.path = ""
        parts?.query = nil
        parts?.fragment = nil
        return (parts?.string ?? server.absoluteString).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
    }

    static func endpoint(_ base: URL, path: String) -> URL {
        let root = base.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let tail = path.hasPrefix("/") ? String(path.dropFirst()) : path
        return URL(string: root + "/" + tail) ?? base.appendingPathComponent(tail)
    }
}
#endif
