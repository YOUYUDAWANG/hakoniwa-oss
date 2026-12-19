import Foundation

enum Base64URL {
    static func encode(_ data: Data) -> String {
        data.base64EncodedString()
            .replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    static func decode(_ text: String) -> Data? {
        var s = text.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        let pad = (4 - s.count % 4) % 4
        s += String(repeating: "=", count: pad)
        return Data(base64Encoded: s)
    }
}

/// 把通行密钥的断言收成网页同一套 JSON，服务端的校验不用分端。
enum WebAuthnJSON {
    static func assertion(credentialID: Data, clientDataJSON: Data, authenticatorData: Data, signature: Data, userHandle: Data?) -> [String: Any] {
        let id = Base64URL.encode(credentialID)
        var response: [String: Any] = [
            "clientDataJSON": Base64URL.encode(clientDataJSON),
            "authenticatorData": Base64URL.encode(authenticatorData),
            "signature": Base64URL.encode(signature),
        ]
        if let userHandle { response["userHandle"] = Base64URL.encode(userHandle) }
        return ["id": id, "rawId": id, "type": "public-key", "response": response, "clientExtensionResults": [String: Any]()]
    }
}

struct SSEEvent: Equatable {
    var id: Int? = nil
    var event: String
    var data: String
}

/// 一行一行吃 SSE。注释行丢掉，空行交出一条事件，保留 id 序号供断线续接。
struct SSEParser {
    private var id: Int?
    private var event = "message"
    private var data: [String] = []

    mutating func consume(_ line: String) -> SSEEvent? {
        let trimmedCR = line.hasSuffix("\r") ? String(line.dropLast()) : line
        if trimmedCR.isEmpty {
            guard !data.isEmpty else {
                id = nil
                event = "message"
                return nil
            }
            let out = SSEEvent(id: id, event: event, data: data.joined(separator: "\n"))
            id = nil
            event = "message"
            data = []
            return out
        }
        if trimmedCR.hasPrefix(":") { return nil }
        if trimmedCR.hasPrefix("id:") {
            let raw = trimmedCR.dropFirst(3).trimmingCharacters(in: .whitespaces)
            id = Int(raw)
        } else if trimmedCR.hasPrefix("event:") {
            event = trimmedCR.dropFirst(6).trimmingCharacters(in: .whitespaces)
        } else if trimmedCR.hasPrefix("data:") {
            var value = trimmedCR.dropFirst(5)
            if value.first == " " { value = value.dropFirst() }
            data.append(String(value))
        }
        return nil
    }
}

struct Me: Decodable {
    var kind: String
    var name: String
    var scopes: [String]
    var isOwner: Bool { kind == "owner" }
}

struct Tension: Decodable, Identifiable, Equatable {
    var kind: String
    var severity: String
    var title: String
    var detail: String
    var action: String
    var id: String { kind }
}

struct Pulse: Decodable {
    var today: String
    var tensions: [Tension]
}

struct WaitingItem: Decodable, Identifiable {
    var id: Int
    var text: String
    var project: String?
}

struct GoalDigest: Decodable, Identifiable {
    var id: Int
    var title: String
    var area: String?
    var daysLeft: Int?
    var daysQuiet: Int?
    var late: Bool?
    var progress: Int?
}

struct TodayBoard: Decodable {
    var today: String
    var waiting: [WaitingItem]
    var goals: [GoalDigest]
}

struct ItemAction: Decodable {
    var type: String?
}

struct ButlerItem: Decodable, Identifiable {
    var id: Int
    var title: String
    var why: String
    var status: String
    var result: String?
    var action: ItemAction?
    var isQuestion: Bool { action?.type == "inquire" }
}

struct ChatTurn: Decodable, Identifiable {
    var id: Int
    var job: String
    var status: String
    var answer: String
    var displayInput: String
    var rootId: Int?
    var error: String?
}

struct ButlerDesk: Decodable {
    var pending: [ButlerItem]
    var inflight: [ButlerItem]
    var recent: [ButlerItem]
    var chatTurns: [ChatTurn]
}

struct Goal: Decodable, Identifiable {
    var id: Int
    var title: String
    var area: String?
    var why: String?
    var measure: String?
    var targetDate: String?
    var status: String
    var progress: Int?
    var syncState: String?
}

struct GoalStep: Decodable, Identifiable {
    var id: Int
    var title: String
    var done: Bool
    var note: String?
}

struct RunSnapshot: Decodable {
    struct Live: Decodable { var partialText: String? }
    var id: Int
    var status: String
    var answer: String?
    var error: String?
    var live: Live?
    var text: String {
        if let answer, !answer.isEmpty { return answer }
        return live?.partialText ?? ""
    }
    var finished: Bool { status != "running" }
}

struct RunStart: Decodable { var run: Int }

struct LifeList<T: Decodable>: Decodable { var items: [T] }
struct StepList: Decodable { var steps: [GoalStep] }

enum LifeJSON {
    static let decoder: JSONDecoder = {
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return d
    }()

    static func decode<T: Decodable>(_ type: T.Type, from data: Data) throws -> T {
        try decoder.decode(type, from: data)
    }
}

enum LifeFailure: LocalizedError {
    case notConfigured
    case http(Int, String)
    case t3StartUncertain
    case t3StartRejected(Int, String)
    case decode
    case noSession

    var errorDescription: String? {
        switch self {
        case .notConfigured:
            return "还没填地址或 key。到设置里填，或用通行密钥登录。"
        case let .http(code, detail), let .t3StartRejected(code, detail):
            if code == 401 { return "登录过期了。用通行密钥再登一次，或检查 key。" }
            if detail.contains("sealed") { return "看这部分要带 sealed 的 key，或用通行密钥登录。" }
            if detail.contains("本人") { return "这步要你本人。用通行密钥登录后再定。" }
            if detail.isEmpty { return "没连上（\(code)）。" }
            return detail
        case .t3StartUncertain:
            return "开单结果待确认，可在原设备重试，或刷新工坊列表核对。"
        case .decode:
            return "回应的格式对不上。"
        case .noSession:
            return "登录成功了，但没有拿到会话。再试一次。"
        }
    }
}

enum LifeDetail {
    private struct T3StartErrorBody: Decodable {
        let error: String?
        let accepted: Bool?
    }

    static func failure(code: Int, body: Data, isT3Start: Bool = false) -> LifeFailure {
        if isT3Start, let payload = try? JSONDecoder().decode(T3StartErrorBody.self, from: body) {
            if payload.accepted == false {
                return .t3StartRejected(code, message(code: code, body: body))
            }
            if payload.error == "uncertain_delivery" {
                return .t3StartUncertain
            }
        }
        return .http(code, message(code: code, body: body))
    }

    static func message(code: Int, body: Data) -> String {
        let raw = String(decoding: body, as: UTF8.self)
        if let data = raw.data(using: .utf8),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let detail = obj["detail"] as? String {
            return String(detail.prefix(160))
        }
        let flat = raw.replacingOccurrences(of: "\n", with: " ")
        return String(flat.prefix(160))
    }
}
