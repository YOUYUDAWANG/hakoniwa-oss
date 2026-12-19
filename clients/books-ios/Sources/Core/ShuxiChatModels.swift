import Foundation

struct ChatThreadSummary: Decodable, Identifiable, Equatable {
    var id: Int
    var title: String
    var pin: String?
    var archived: Bool

    enum CodingKeys: String, CodingKey { case id, title, pin, archived }

    init(id: Int, title: String = "", pin: String? = nil, archived: Bool = false) {
        self.id = id
        self.title = title
        self.pin = pin
        self.archived = archived
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(Int.self, forKey: .id)
        title = (try c.decodeIfPresent(String.self, forKey: .title)) ?? ""
        pin = try c.decodeIfPresent(String.self, forKey: .pin)
        archived = (try c.decodeIfPresent(Bool.self, forKey: .archived)) ?? false
    }
}

struct ChatThreadsResponse: Decodable, Equatable {
    var threads: [ChatThreadSummary]
    var pinned: [ChatThreadSummary]

    enum CodingKeys: String, CodingKey { case threads, pinned }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        threads = (try c.decodeIfPresent([ChatThreadSummary].self, forKey: .threads)) ?? []
        pinned = (try c.decodeIfPresent([ChatThreadSummary].self, forKey: .pinned)) ?? []
    }
}

struct ChatThreadDetailResponse: Decodable, Equatable {
    var thread: ChatThreadSummary
    var messages: [ChatMessage]

    enum CodingKeys: String, CodingKey { case thread, messages }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        thread = try c.decode(ChatThreadSummary.self, forKey: .thread)
        messages = (try c.decodeIfPresent([ChatMessage].self, forKey: .messages)) ?? []
    }
}

struct ChatPart: Decodable, Equatable {
    var type: String
    var text: String?
}

struct ChatMessage: Decodable, Identifiable, Equatable {
    var id: Int
    var role: String
    var speaker: String?
    var parts: [ChatPart]
    var status: String
    var error: String?
    var createdAt: String?

    var plainText: String {
        let joined = parts.compactMap { $0.type == "text" ? $0.text : nil }
            .joined(separator: "\n")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        if !joined.isEmpty { return joined }
        if status == "failed", let error, !error.isEmpty { return error }
        return ""
    }

    enum CodingKeys: String, CodingKey { case id, role, speaker, parts, status, error, createdAt }

    init(id: Int, role: String, speaker: String? = nil, parts: [ChatPart] = [], status: String = "done", error: String? = nil, createdAt: String? = nil) {
        self.id = id
        self.role = role
        self.speaker = speaker
        self.parts = parts
        self.status = status
        self.error = error
        self.createdAt = createdAt
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(Int.self, forKey: .id)
        role = (try c.decodeIfPresent(String.self, forKey: .role)) ?? "assistant"
        speaker = try c.decodeIfPresent(String.self, forKey: .speaker)
        parts = (try c.decodeIfPresent([ChatPart].self, forKey: .parts)) ?? []
        status = (try c.decodeIfPresent(String.self, forKey: .status)) ?? "done"
        error = try c.decodeIfPresent(String.self, forKey: .error)
        createdAt = try c.decodeIfPresent(String.self, forKey: .createdAt)
    }
}

struct ChatStartPayload: Decodable, Equatable {
    var thread: ChatThreadSummary
    var user: ChatMessage?
    var assistant: ChatMessage
}

struct ChatNijikaSnapshot: Decodable, Equatable {
    var messageId: Int
    var said: String
    var status: String
    var text: String

    enum CodingKeys: String, CodingKey { case messageId, said, status, text }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        messageId = (try c.decodeIfPresent(Int.self, forKey: .messageId)) ?? 0
        said = (try c.decodeIfPresent(String.self, forKey: .said)) ?? ""
        status = (try c.decodeIfPresent(String.self, forKey: .status)) ?? ""
        text = (try c.decodeIfPresent(String.self, forKey: .text)) ?? ""
    }
}

struct ChatDonePayload: Decodable, Equatable { var message: ChatMessage }
struct ChatErrorPayload: Decodable, Equatable { var message: ChatMessage?; var detail: String? }

enum ChatSSEFrame: Equatable {
    case start(seq: Int?, payload: ChatStartPayload)
    case nijika(seq: Int?, snapshot: ChatNijikaSnapshot)
    case done(seq: Int?, message: ChatMessage)
    case error(seq: Int?, message: ChatMessage?, detail: String?)
    case ignored
}

enum ChatSSEDecoder {
    static func decode(_ event: SSEEvent) throws -> ChatSSEFrame? {
        guard let data = event.data.data(using: .utf8) else { return nil }
        switch event.event {
        case "start":
            return .start(seq: event.id, payload: try LifeJSON.decode(ChatStartPayload.self, from: data))
        case "nijika":
            return .nijika(seq: event.id, snapshot: try LifeJSON.decode(ChatNijikaSnapshot.self, from: data))
        case "done":
            return .done(seq: event.id, message: try LifeJSON.decode(ChatDonePayload.self, from: data).message)
        case "error":
            let err = try LifeJSON.decode(ChatErrorPayload.self, from: data)
            return .error(seq: event.id, message: err.message, detail: err.detail ?? err.message?.error)
        default:
            return .ignored
        }
    }
}
