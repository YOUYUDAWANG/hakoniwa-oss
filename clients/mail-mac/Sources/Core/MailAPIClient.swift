import Foundation

struct MailClientError: LocalizedError, Sendable {
    let status: Int
    let message: String

    var errorDescription: String? { message }
    var isUnauthorized: Bool { status == 401 }
    var isConflict: Bool { status == 409 }
}

enum MailStreamSignal: Equatable, Sendable {
    case connected
    case disconnected
    case mailChanged
}

struct MailSSEFrame: Equatable, Sendable {
    let id: String?
    let event: String
    let data: String
}

/// 严格遵循 WHATWG SSE 规范的增量行解析器（修复 Swift `AsyncBytes.lines` 吞掉空行 `\n\n` 导致事件永不触发的问题）。
struct MailSSEParser: Sendable {
    private var byteBuffer = Data()
    private var currentID: String?
    private var currentEvent: String = ""
    private var dataLines: [String] = []
    var lastEventID: String?

    mutating func feed(_ byte: UInt8) -> MailSSEFrame? {
        if byte == 0x0A { // '\n'
            if byteBuffer.last == 0x0D { // strip '\r'
                byteBuffer.removeLast()
            }
            let line = String(decoding: byteBuffer, as: UTF8.self)
            byteBuffer.removeAll(keepingCapacity: true)
            return processLine(line)
        }
        byteBuffer.append(byte)
        return nil
    }

    mutating func feed(_ chunk: Data) -> [MailSSEFrame] {
        var frames: [MailSSEFrame] = []
        for b in chunk {
            if let f = feed(b) {
                frames.append(f)
            }
        }
        return frames
    }

    private mutating func processLine(_ line: String) -> MailSSEFrame? {
        if line.isEmpty {
            guard !dataLines.isEmpty || !currentEvent.isEmpty else {
                currentID = nil
                return nil
            }
            let frame = MailSSEFrame(
                id: currentID,
                event: currentEvent.isEmpty ? "message" : currentEvent,
                data: dataLines.joined(separator: "\n")
            )
            if let cid = currentID, !cid.isEmpty {
                lastEventID = cid
            }
            currentID = nil
            currentEvent = ""
            dataLines.removeAll(keepingCapacity: true)
            return frame
        }
        if line.hasPrefix(":") {
            return nil // comment / keep-alive ping
        }
        if let colon = line.firstIndex(of: ":") {
            let field = String(line[..<colon])
            var value = String(line[line.index(after: colon)...])
            if value.hasPrefix(" ") {
                value.removeFirst()
            }
            switch field {
            case "id":
                currentID = value
            case "event":
                currentEvent = value
            case "data":
                dataLines.append(value)
            default:
                break
            }
        }
        return nil
    }
}

final class MailAPIClient: @unchecked Sendable {
    let auth: MailAuthManager
    private let session: URLSession
    private let streamSession: URLSession
    private let decoder: JSONDecoder

    init(auth: MailAuthManager, session: URLSession? = nil) {
        self.auth = auth
        if let session {
            self.session = session
            self.streamSession = session
        } else {
            let cfg = URLSessionConfiguration.ephemeral
            cfg.httpCookieAcceptPolicy = .never
            cfg.httpShouldSetCookies = false
            cfg.httpMaximumConnectionsPerHost = 8
            cfg.timeoutIntervalForRequest = 35
            cfg.timeoutIntervalForResource = 120
            self.session = URLSession(configuration: cfg)

            // 独立长连接 SSE Session：避免 120 秒资源超时反复掐断实时推送
            let scfg = URLSessionConfiguration.ephemeral
            scfg.httpCookieAcceptPolicy = .never
            scfg.httpShouldSetCookies = false
            scfg.timeoutIntervalForRequest = 75
            scfg.timeoutIntervalForResource = 60 * 60 * 24
            scfg.waitsForConnectivity = true
            self.streamSession = URLSession(configuration: scfg)
        }
        self.decoder = JSONDecoder()
    }

    var baseURL: URL { auth.baseURL }

    // MARK: - Core Request Engine

    func buildRequest(
        path: String,
        query: [URLQueryItem] = [],
        method: String = "GET",
        body: Data? = nil,
        contentType: String? = nil,
        accept: String = "application/json"
    ) throws -> URLRequest {
        let trimmed = path.hasPrefix("/") ? String(path.dropFirst()) : path
        let url: URL
        if let encodedPathURL = URL(string: trimmed, relativeTo: baseURL)?.absoluteURL,
           var comps = URLComponents(url: encodedPathURL, resolvingAgainstBaseURL: false) {
            if !query.isEmpty {
                var existing = comps.queryItems ?? []
                existing.append(contentsOf: query)
                comps.queryItems = existing
            }
            guard let built = comps.url else {
                throw MailClientError(status: 0, message: "无效请求地址：\(path)")
            }
            url = built
        } else {
            throw MailClientError(status: 0, message: "无效请求地址：\(path)")
        }

        var req = URLRequest(url: url)
        req.httpMethod = method
        req.setValue(accept, forHTTPHeaderField: "Accept")
        req.setValue(baseURL.absoluteString, forHTTPHeaderField: "Origin")
        req.setValue("MailMac", forHTTPHeaderField: "X-Requested-With")
        if let contentType {
            req.setValue(contentType, forHTTPHeaderField: "Content-Type")
        }
        if let cookie = auth.cookieHeader(for: url) {
            req.setValue(cookie, forHTTPHeaderField: "Cookie")
        }
        req.httpBody = body
        return req
    }

    func requestData(
        path: String,
        query: [URLQueryItem] = [],
        method: String = "GET",
        body: Data? = nil,
        contentType: String? = nil,
        accept: String = "application/json"
    ) async throws -> (Data, HTTPURLResponse) {
        let req = try buildRequest(path: path, query: query, method: method, body: body, contentType: contentType, accept: accept)
        let (data, response) = try await session.data(for: req)
        guard let http = response as? HTTPURLResponse else {
            throw MailClientError(status: 0, message: "服务器响应异常")
        }
        guard (200..<300).contains(http.statusCode) else {
            let detail = Self.extractErrorDetail(from: data) ?? "请求失败（HTTP \(http.statusCode)）"
            throw MailClientError(status: http.statusCode, message: detail)
        }
        return (data, http)
    }

    func requestJSON<T: Decodable>(
        _ type: T.Type,
        path: String,
        query: [URLQueryItem] = [],
        method: String = "GET",
        jsonBody: [String: Any]? = nil
    ) async throws -> T {
        let bodyData = try jsonBody.map { try JSONSerialization.data(withJSONObject: $0) }
        let (data, _) = try await requestData(
            path: path,
            query: query,
            method: method,
            body: bodyData,
            contentType: bodyData == nil ? nil : "application/json"
        )
        do {
            return try decoder.decode(T.self, from: data)
        } catch {
            throw MailClientError(status: 0, message: "读取邮件数据时出错，请稍后重试")
        }
    }

    private static func extractErrorDetail(from data: Data) -> String? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        if let d = obj["detail"] as? String, !d.isEmpty { return d }
        if let e = obj["error"] as? String, !e.isEmpty { return e }
        return nil
    }

    private static func escapePathSegment(_ raw: String) -> String {
        var allowed = CharacterSet.urlPathAllowed
        allowed.remove(charactersIn: "/?&=#+")
        return raw.addingPercentEncoding(withAllowedCharacters: allowed) ?? raw
    }

    // MARK: - Threads & Search

    func fetchThreads(
        tab: MailTab,
        account: String = "all",
        query: String = "",
        fresh: Bool = false,
        unreadOnly: Bool = false,
        hasAttachment: Bool = false,
        domain: String = "",
        grouped: Bool = false,
        offset: Int = 0,
        limit: Int = 60
    ) async throws -> MailThreadsResponse {
        var items: [URLQueryItem] = [
            URLQueryItem(name: "tab", value: tab.rawValue),
            URLQueryItem(name: "account", value: account),
            URLQueryItem(name: "limit", value: String(limit)),
            URLQueryItem(name: "offset", value: String(offset)),
        ]
        if !query.isEmpty { items.append(URLQueryItem(name: "q", value: query)) }
        if fresh { items.append(URLQueryItem(name: "fresh", value: "1")) }
        if unreadOnly { items.append(URLQueryItem(name: "unread_only", value: "1")) }
        if hasAttachment { items.append(URLQueryItem(name: "has_attachment", value: "1")) }
        if !domain.isEmpty { items.append(URLQueryItem(name: "domain", value: domain)) }
        if grouped { items.append(URLQueryItem(name: "grouped", value: "1")) }
        return try await requestJSON(MailThreadsResponse.self, path: "/api/mailbox/threads", query: items)
    }

    func fetchThreadDetail(
        threadKey: String,
        account: String? = nil,
        messageID: String? = nil,
        showImages: Bool = false
    ) async throws -> MailThreadDetail {
        let encodedTK = Self.escapePathSegment(threadKey)
        var items: [URLQueryItem] = []
        if let account, !account.isEmpty, account != "all" {
            items.append(URLQueryItem(name: "account", value: account))
        }
        if let messageID, !messageID.isEmpty {
            items.append(URLQueryItem(name: "message_id", value: messageID))
        }
        if showImages {
            items.append(URLQueryItem(name: "show_images", value: "1"))
        }
        return try await requestJSON(MailThreadDetail.self, path: "/api/mailbox/threads/\(encodedTK)", query: items)
    }

    func threadAction(
        threadKey: String,
        action: String,
        account: String? = nil,
        preset: String = "",
        untilISO: String = "",
        days: Int = 3
    ) async throws {
        let encodedTK = Self.escapePathSegment(threadKey)
        let encodedAct = Self.escapePathSegment(action)
        var body: [String: Any] = ["days": days]
        if let account, !account.isEmpty, account != "all" { body["account"] = account }
        if !preset.isEmpty { body["preset"] = preset }
        if !untilISO.isEmpty { body["until"] = untilISO }
        _ = try await requestData(
            path: "/api/mailbox/threads/\(encodedTK)/\(encodedAct)",
            method: "POST",
            body: try JSONSerialization.data(withJSONObject: body),
            contentType: "application/json"
        )
    }

    func batchThreadAction(
        items: [(account: String, threadKey: String)],
        action: String,
        preset: String = "",
        untilISO: String = ""
    ) async throws {
        let payloadItems = items.map { ["account": $0.account, "thread_key": $0.threadKey] }
        var body: [String: Any] = [
            "items": payloadItems,
            "action": action,
        ]
        if !preset.isEmpty { body["preset"] = preset }
        if !untilISO.isEmpty { body["until"] = untilISO }
        _ = try await requestData(
            path: "/api/mailbox/threads/batch",
            method: "POST",
            body: try JSONSerialization.data(withJSONObject: body),
            contentType: "application/json"
        )
    }

    func markAllRead(tab: MailTab, account: String, domain: String = "") async throws -> MailMarkAllReadResponse {
        var body: [String: Any] = [
            "tab": tab.rawValue,
            "account": account,
        ]
        if !domain.isEmpty { body["domain"] = domain }
        return try await requestJSON(
            MailMarkAllReadResponse.self,
            path: "/api/mailbox/threads/mark-all-read",
            method: "POST",
            jsonBody: body
        )
    }

    func remoteSearch(query: String, account: String = "all", limit: Int = 25) async throws -> MailRemoteSearchResponse {
        var items = [
            URLQueryItem(name: "q", value: query),
            URLQueryItem(name: "limit", value: String(limit)),
        ]
        if !account.isEmpty && account != "all" {
            items.append(URLQueryItem(name: "account", value: account))
        }
        return try await requestJSON(MailRemoteSearchResponse.self, path: "/api/mailbox/remote-search", query: items)
    }

    // MARK: - Message Level Actions

    func markMailInfoDone(msgID: String) async throws {
        let encodedID = Self.escapePathSegment(msgID)
        _ = try await requestData(path: "/api/mail/info/\(encodedID)/done", method: "POST", body: Data("{}".utf8), contentType: "application/json")
    }

    func muteSender(msgID: String, archiveExisting: Bool = true, unsubscribe: Bool = false) async throws {
        let encodedID = Self.escapePathSegment(msgID)
        let body: [String: Any] = [
            "archive_existing": archiveExisting,
            "unsubscribe": unsubscribe,
        ]
        _ = try await requestData(
            path: "/api/mailbox/messages/\(encodedID)/mute-sender",
            method: "POST",
            body: try JSONSerialization.data(withJSONObject: body),
            contentType: "application/json"
        )
    }

    func translateMessage(msgID: String, targetLang: String = "zh-CN", account: String? = nil) async throws -> MailTranslationResponse {
        let encodedID = Self.escapePathSegment(msgID)
        var body: [String: Any] = ["target_lang": targetLang]
        if let account, !account.isEmpty { body["account"] = account }
        return try await requestJSON(MailTranslationResponse.self, path: "/api/mailbox/messages/\(encodedID)/translate", method: "POST", jsonBody: body)
    }

    func respondICS(msgID: String, status: String, account: String? = nil, sendReply: Bool = true) async throws -> MailICSRSVPResponse {
        let encodedID = Self.escapePathSegment(msgID)
        var body: [String: Any] = [
            "status": status,
            "send_reply": sendReply,
        ]
        if let account, !account.isEmpty { body["account"] = account }
        return try await requestJSON(MailICSRSVPResponse.self, path: "/api/mailbox/messages/\(encodedID)/ics-rsvp", method: "POST", jsonBody: body)
    }

    func trustImageSender(_ sender: String) async throws {
        _ = try await requestData(
            path: "/api/mailbox/image-trust",
            method: "POST",
            body: try JSONSerialization.data(withJSONObject: ["sender": sender]),
            contentType: "application/json"
        )
    }

    func untrustImageSender(_ sender: String) async throws {
        _ = try await requestData(
            path: "/api/mailbox/image-trust",
            query: [URLQueryItem(name: "sender", value: sender)],
            method: "DELETE"
        )
    }

    private static func escapeNestedPath(_ raw: String) -> String {
        raw.split(separator: "/", omittingEmptySubsequences: false)
            .map { escapePathSegment(String($0)) }
            .joined(separator: "/")
    }

    func downloadAttachment(msgID: String, partID: String, account: String? = nil, inline: Bool = false) async throws -> (Data, String) {
        let encodedMsg = Self.escapePathSegment(msgID)
        let encodedPart = Self.escapeNestedPath(partID)
        var items: [URLQueryItem] = []
        if let account, !account.isEmpty { items.append(URLQueryItem(name: "account", value: account)) }
        if inline { items.append(URLQueryItem(name: "inline", value: "1")) }
        let (data, resp) = try await requestData(
            path: "/api/mailbox/messages/\(encodedMsg)/attachments/\(encodedPart)",
            query: items,
            accept: "*/*"
        )
        let mime = resp.value(forHTTPHeaderField: "Content-Type") ?? "application/octet-stream"
        return (data, mime)
    }

    func downloadOutboxAttachment(blobKey: String, inline: Bool = false) async throws -> (Data, String) {
        let encodedKey = Self.escapePathSegment(blobKey)
        var items: [URLQueryItem] = []
        if inline { items.append(URLQueryItem(name: "inline", value: "1")) }
        let (data, resp) = try await requestData(
            path: "/api/mailbox/outbox/attachments/\(encodedKey)",
            query: items,
            accept: "*/*"
        )
        let mime = resp.value(forHTTPHeaderField: "Content-Type") ?? "application/octet-stream"
        return (data, mime)
    }

    /// 供 WKURLSchemeHandler 加载同源安全代理图片（/api/mailbox/img-proxy 或 /api/mailbox/messages/.../cid/...）
    func fetchSameOriginResource(relativePathAndQuery: String) async throws -> (Data, String) {
        guard relativePathAndQuery.hasPrefix("/api/mailbox/img-proxy")
                || relativePathAndQuery.hasPrefix("/api/mailbox/messages/") else {
            throw MailClientError(status: 403, message: "拒绝访问非邮件图片代理路径")
        }
        guard let url = URL(string: relativePathAndQuery, relativeTo: baseURL)?.absoluteURL else {
            throw MailClientError(status: 400, message: "无效图片路径")
        }
        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.setValue("*/*", forHTTPHeaderField: "Accept")
        if let cookie = auth.cookieHeader(for: url) {
            req.setValue(cookie, forHTTPHeaderField: "Cookie")
        }
        let (data, response) = try await session.data(for: req)
        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
            throw MailClientError(status: (response as? HTTPURLResponse)?.statusCode ?? 500, message: "图片加载失败")
        }
        let mime = http.value(forHTTPHeaderField: "Content-Type") ?? "image/png"
        return (data, mime)
    }

    // MARK: - Outbox, Drafts, Send, Undo & Attachments

    func fetchOutbox() async throws -> MailOutboxResponse {
        try await requestJSON(MailOutboxResponse.self, path: "/api/mailbox/outbox")
    }

    func saveDraft(
        outboxID: Int?,
        account: String,
        to: String,
        cc: String,
        bcc: String,
        subject: String,
        body: String,
        replyTo: String,
        attachments: [MailOutboxAttachment],
        preservePending: Bool = false
    ) async throws -> MailOutboxItem {
        var payload: [String: Any] = [
            "account": account,
            "to": to,
            "cc": cc,
            "bcc": bcc,
            "subject": subject,
            "body": body,
            "attachments": attachments.map(\.jsonPayload),
        ]
        if let outboxID { payload["outbox_id"] = outboxID }
        if !replyTo.isEmpty { payload["reply_to"] = replyTo }
        if preservePending { payload["preserve_pending"] = true }
        return try await requestJSON(MailOutboxItem.self, path: "/api/mailbox/drafts", method: "POST", jsonBody: payload)
    }

    func composeAndSend(
        outboxID: Int?,
        account: String,
        to: String,
        cc: String,
        bcc: String,
        subject: String,
        body: String,
        replyTo: String,
        attachments: [MailOutboxAttachment],
        undoSeconds: Int = 10,
        waitReplyDays: Int? = nil
    ) async throws -> MailOutboxItem {
        var payload: [String: Any] = [
            "account": account,
            "to": to,
            "cc": cc,
            "bcc": bcc,
            "subject": subject,
            "body": body,
            "attachments": attachments.map(\.jsonPayload),
            "send": true,
            "undo_seconds": undoSeconds,
        ]
        if let outboxID { payload["outbox_id"] = outboxID }
        if !replyTo.isEmpty { payload["reply_to"] = replyTo }
        if let waitReplyDays, waitReplyDays > 0 { payload["wait_reply_days"] = waitReplyDays }
        return try await requestJSON(MailOutboxItem.self, path: "/api/mailbox/outbox", method: "POST", jsonBody: payload)
    }

    func sendExistingOutbox(
        outboxID: Int,
        edits: [String: Any]? = nil,
        undoSeconds: Int = 10,
        waitReplyDays: Int? = nil
    ) async throws -> MailOutboxItem {
        var payload = edits ?? [:]
        payload["undo_seconds"] = undoSeconds
        if let waitReplyDays, waitReplyDays > 0 { payload["wait_reply_days"] = waitReplyDays }
        return try await requestJSON(MailOutboxItem.self, path: "/api/mailbox/outbox/\(outboxID)/send", method: "POST", jsonBody: payload)
    }

    func undoSend(outboxID: Int) async throws -> MailOutboxItem {
        try await requestJSON(MailOutboxItem.self, path: "/api/mailbox/outbox/\(outboxID)/undo", method: "POST", jsonBody: [:])
    }

    func flushQueued(outboxID: Int? = nil) async throws {
        var payload: [String: Any] = [:]
        if let outboxID { payload["outbox_id"] = outboxID }
        _ = try await requestData(
            path: "/api/mailbox/outbox/flush",
            method: "POST",
            body: try JSONSerialization.data(withJSONObject: payload),
            contentType: "application/json"
        )
    }

    func cancelOutbox(outboxID: Int) async throws {
        _ = try await requestData(
            path: "/api/mailbox/outbox/\(outboxID)/cancel",
            method: "POST",
            body: Data("{}".utf8),
            contentType: "application/json"
        )
    }

    func uploadAttachment(data: Data, filename: String, mime: String) async throws -> MailOutboxAttachment {
        let boundary = "----MailMacBoundary\(UUID().uuidString.replacingOccurrences(of: "-", with: ""))"
        var body = Data()
        let safeFilename = filename.replacingOccurrences(of: "\"", with: "_")
        body.append(Data("--\(boundary)\r\n".utf8))
        body.append(Data("Content-Disposition: form-data; name=\"file\"; filename=\"\(safeFilename)\"\r\n".utf8))
        body.append(Data("Content-Type: \(mime)\r\n\r\n".utf8))
        body.append(data)
        body.append(Data("\r\n--\(boundary)--\r\n".utf8))

        let (respData, _) = try await requestData(
            path: "/api/mailbox/outbox/attachments",
            method: "POST",
            body: body,
            contentType: "multipart/form-data; boundary=\(boundary)"
        )
        return try decoder.decode(MailOutboxAttachment.self, from: respData)
    }

    func copyAttachmentFromMessage(msgID: String, partID: String, account: String?) async throws -> MailOutboxAttachment {
        var payload: [String: Any] = [
            "msg_id": msgID,
            "part_id": partID,
        ]
        if let account, !account.isEmpty { payload["account"] = account }
        return try await requestJSON(MailOutboxAttachment.self, path: "/api/mailbox/outbox/attachments/from-message", method: "POST", jsonBody: payload)
    }

    func suggestContacts(query: String, limit: Int = 12) async throws -> [MailContactSuggestion] {
        struct Wrapper: Decodable { let items: [MailContactSuggestion] }
        let res = try await requestJSON(
            Wrapper.self,
            path: "/api/mailbox/contacts",
            query: [URLQueryItem(name: "q", value: query), URLQueryItem(name: "limit", value: String(limit))]
        )
        return res.items
    }

    // MARK: - Triage, Sender Routes, Bundle & Shield

    func applySenderRoute(
        matchType: String,
        matchValue: String,
        displayName: String,
        route: String,
        allowUrgent: Bool,
        source: String = "read_once"
    ) async throws {
        let payload: [String: Any] = [
            "match_type": matchType,
            "match_value": matchValue,
            "display_name": displayName,
            "route": route,
            "category": route == "archive" ? "archive" : "auto",
            "allow_urgent": allowUrgent,
            "source": source,
            "apply_existing": true,
        ]
        _ = try await requestData(
            path: "/api/mailbox/sender-routes",
            method: "POST",
            body: try JSONSerialization.data(withJSONObject: payload),
            contentType: "application/json"
        )
    }

    func deleteSenderRoute(routeID: Int) async throws {
        _ = try await requestData(path: "/api/mailbox/sender-routes/\(routeID)", method: "DELETE")
    }

    func deleteAttentionRule(ruleID: Int) async throws {
        _ = try await requestData(path: "/api/attention/rules/\(ruleID)", method: "DELETE")
    }

    func bundleAction(domain: String, action: String, allowUrgent: Bool = false, account: String = "all") async throws {
        var payload: [String: Any] = [
            "domain": domain,
            "action": action,
            "allow_urgent": allowUrgent,
        ]
        if !account.isEmpty && account != "all" { payload["account"] = account }
        _ = try await requestData(
            path: "/api/mailbox/bundles/action",
            method: "POST",
            body: try JSONSerialization.data(withJSONObject: payload),
            contentType: "application/json"
        )
    }

    func triageSweep(mode: String, dryRun: Bool) async throws -> MailTriageSweepResult {
        try await requestJSON(
            MailTriageSweepResult.self,
            path: "/api/mailbox/triage-sweep",
            method: "POST",
            jsonBody: ["mode": mode, "dry_run": dryRun]
        )
    }

    func fetchShieldOverview() async throws -> MailShieldOverview {
        try await requestJSON(MailShieldOverview.self, path: "/api/mailbox/shield")
    }

    // MARK: - Accounts & Sync Management

    func fetchMailStatus() async throws -> MailAccountStatusResponse {
        try await requestJSON(MailAccountStatusResponse.self, path: "/api/mail")
    }

    func triggerSync() async throws {
        _ = try await requestData(path: "/api/mail/sync", method: "POST", body: Data("{}".utf8), contentType: "application/json")
    }

    func setPrimaryAccount(_ email: String) async throws -> MailAccountStatusResponse {
        try await requestJSON(MailAccountStatusResponse.self, path: "/api/mail/primary", method: "POST", jsonBody: ["email": email])
    }

    func updateAccountMeta(email: String, displayLabel: String, colorTag: String) async throws -> MailAccountStatusResponse {
        let encoded = Self.escapePathSegment(email)
        return try await requestJSON(
            MailAccountStatusResponse.self,
            path: "/api/mail/accounts/\(encoded)/meta",
            method: "POST",
            jsonBody: ["display_label": displayLabel, "color_tag": colorTag]
        )
    }

    func addIMAPAccount(provider: String, email: String, password: String, host: String, port: Int) async throws {
        let payload: [String: Any] = [
            "provider": provider,
            "email": email,
            "password": password,
            "host": host,
            "port": port,
        ]
        _ = try await requestData(
            path: "/api/mail/imap",
            method: "POST",
            body: try JSONSerialization.data(withJSONObject: payload),
            contentType: "application/json"
        )
    }

    func disconnectAccount(_ email: String) async throws {
        let encoded = Self.escapePathSegment(email)
        _ = try await requestData(path: "/api/mail/accounts/\(encoded)/delete", method: "POST", body: Data("{}".utf8), contentType: "application/json")
    }

    func gmailConnectURL() -> URL {
        baseURL.appendingPathComponent("api/connect/gmail/start")
    }

    // MARK: - Real-time SSE Event Stream (/api/space/stream)

    func streamMailEvents() -> AsyncStream<MailStreamSignal> {
        AsyncStream { continuation in
            let task = Task.detached { [weak self] in
                guard let self else {
                    continuation.finish()
                    return
                }
                var backoff: UInt64 = 2
                var lastEventID: String?
                while !Task.isCancelled {
                    do {
                        var req = try self.buildRequest(path: "/api/space/stream", accept: "text/event-stream")
                        req.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
                        if let lastID = lastEventID, !lastID.isEmpty {
                            req.setValue(lastID, forHTTPHeaderField: "Last-Event-ID")
                        }
                        let (bytes, response) = try await self.streamSession.bytes(for: req)
                        guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
                            continuation.yield(.disconnected)
                            try await Task.sleep(nanoseconds: backoff * 1_000_000_000)
                            backoff = min(30, backoff * 2)
                            continue
                        }
                        backoff = 2
                        continuation.yield(.connected)
                        var parser = MailSSEParser()
                        parser.lastEventID = lastEventID
                        for try await byte in bytes {
                            if Task.isCancelled { break }
                            if let frame = parser.feed(byte) {
                                lastEventID = parser.lastEventID
                                if frame.event == "resync" {
                                    continuation.yield(.mailChanged)
                                } else if frame.event == "resource_changed" || frame.data.contains("\"mail\"") {
                                    if frame.data.contains("\"collection\":\"mail\"")
                                        || frame.data.contains("\"collection\": \"mail\"")
                                        || frame.data.contains("\"mail\"") {
                                        continuation.yield(.mailChanged)
                                    }
                                }
                            }
                        }
                        continuation.yield(.disconnected)
                    } catch {
                        if Task.isCancelled { break }
                        continuation.yield(.disconnected)
                        try? await Task.sleep(nanoseconds: backoff * 1_000_000_000)
                        backoff = min(30, backoff * 2)
                    }
                }
                continuation.finish()
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }
}
