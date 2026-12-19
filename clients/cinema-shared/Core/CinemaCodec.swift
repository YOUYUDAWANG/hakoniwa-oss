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

enum WebAuthnJSON {
    static func assertion(
        credentialID: Data,
        clientDataJSON: Data,
        authenticatorData: Data,
        signature: Data,
        userHandle: Data?
    ) -> [String: Any] {
        let id = Base64URL.encode(credentialID)
        var response: [String: Any] = [
            "clientDataJSON": Base64URL.encode(clientDataJSON),
            "authenticatorData": Base64URL.encode(authenticatorData),
            "signature": Base64URL.encode(signature),
        ]
        if let userHandle { response["userHandle"] = Base64URL.encode(userHandle) }
        return [
            "id": id,
            "rawId": id,
            "type": "public-key",
            "response": response,
            "clientExtensionResults": [String: Any](),
        ]
    }
}

struct SSEEvent: Equatable {
    var id: Int? = nil
    var event: String
    var data: String
}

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
            id = Int(trimmedCR.dropFirst(3).trimmingCharacters(in: .whitespaces))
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

enum CinemaJSON {
    static func decode<T: Decodable>(_ type: T.Type, from data: Data) throws -> T {
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return try d.decode(type, from: data)
    }
}

enum CinemaFailure: LocalizedError, Equatable {
    case notConfigured
    case http(Int, String)
    case decode(String)
    case noSession

    var errorDescription: String? {
        switch self {
        case .notConfigured:
            return "还没配置服务地址，请先登录箱庭。"
        case let .http(code, detail):
            if code == 401 { return "登录已过期，请重新验证。" }
            if code == 409 { return detail.isEmpty ? "影视库尚未连接。" : detail }
            if detail.isEmpty { return "请求失败（HTTP \(code)）。" }
            return detail
        case let .decode(msg):
            return msg.isEmpty ? "服务器返回格式对不上。" : "解析失败：\(msg)"
        case .noSession:
            return "登录成功了，但未取得会话，请重试。"
        }
    }
}

enum CinemaErrorDetail {
    static func failure(code: Int, body: Data) -> CinemaFailure {
        .http(code, message(code: code, body: body))
    }

    static func message(code: Int, body: Data) -> String {
        let raw = String(decoding: body, as: UTF8.self)
        if let data = raw.data(using: .utf8),
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            if let detail = obj["detail"] as? String, !detail.isEmpty {
                return String(detail.prefix(180))
            }
            if let err = obj["error"] as? String, !err.isEmpty {
                return String(err.prefix(180))
            }
        }
        if let first = raw.split(separator: "\n").first {
            return String(first.prefix(160))
        }
        return ""
    }
}
