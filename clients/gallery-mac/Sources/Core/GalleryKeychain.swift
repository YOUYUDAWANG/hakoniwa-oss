import Foundation
import Security

/// 持久化在 Keychain 中的箱庭独立看图会话凭据。
struct GalleryStoredSession: Codable, Equatable, Sendable {
    let token: String
    let method: GalleryAuthMethod
    var deviceName: String?

    init(token: String, method: GalleryAuthMethod, deviceName: String? = nil) {
        self.token = token
        self.method = method
        self.deviceName = deviceName
    }
}

/// 凭据持久化存储契约：生产走 macOS Keychain，无宿主单元测试可替换为内存实现。
protocol GalleryCredentialStore: Sendable {
    func loadSession() -> GalleryStoredSession?
    func saveSession(_ session: GalleryStoredSession) throws
    func clearSession()
}

/// macOS Keychain 存储（独立 Service `org.hakoniwa.gallery`，避免与箱庭旧壳/书箱冲突）。
final class GalleryKeychainStore: GalleryCredentialStore, @unchecked Sendable {
    private let service: String
    private let account: String
    private let sharedSSO: HakoniwaSharedSessionStore?

    init(
        service: String = "org.hakoniwa.gallery",
        account: String = "hk_gallery_session_v1",
        sharedSSO: HakoniwaSharedSessionStore? = .shared
    ) {
        self.service = service
        self.account = account
        self.sharedSSO = sharedSSO
    }

    private var storage: MacSessionKeychain { .init(service: service, account: account) }

    func loadSession() -> GalleryStoredSession? {
        if let shared = sharedSSO?.load(), !shared.token.isEmpty {
            return GalleryStoredSession(
                token: shared.token,
                method: shared.isOIDC ? .oidc : .passkey,
                deviceName: shared.deviceName
            )
        }
        guard let data = storage.load() else { return nil }
        if let decoded = try? JSONDecoder().decode(GalleryStoredSession.self, from: data),
           !decoded.token.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            _ = sharedSSO?.saveToken(
                decoded.token,
                cookieName: decoded.method.cookieName,
                deviceName: decoded.deviceName
            )
            return decoded
        }
        return nil
    }

    func saveSession(_ session: GalleryStoredSession) throws {
        let cleaned = session.token.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty else {
            clearSession()
            return
        }
        let payload = GalleryStoredSession(token: cleaned, method: session.method, deviceName: session.deviceName)
        let data = try JSONEncoder().encode(payload)
        let status = storage.save(data)
        _ = sharedSSO?.saveToken(
            cleaned,
            cookieName: session.method.cookieName,
            deviceName: session.deviceName
        )
        guard status == errSecSuccess else {
            throw GalleryError(message: "无法保存会话到钥匙串（错误码 \(status)）", status: Int(status))
        }
    }

    func clearSession() {
        let localToken: String? = storage.load()
            .flatMap { try? JSONDecoder().decode(GalleryStoredSession.self, from: $0) }?.token
        storage.clear()
        sharedSSO?.clear(matchingToken: localToken)
    }
}

/// 供 headless 单元测试使用的内存凭据存储（不触碰系统钥匙串）。
final class InMemoryGalleryCredentialStore: GalleryCredentialStore, @unchecked Sendable {
    private let lock = NSLock()
    private var stored: GalleryStoredSession?

    init(initial: GalleryStoredSession? = nil) {
        self.stored = initial
    }

    func loadSession() -> GalleryStoredSession? {
        lock.withLock { stored }
    }

    func saveSession(_ session: GalleryStoredSession) throws {
        lock.withLock {
            let cleaned = session.token.trimmingCharacters(in: .whitespacesAndNewlines)
            stored = cleaned.isEmpty ? nil : GalleryStoredSession(token: cleaned, method: session.method, deviceName: session.deviceName)
        }
    }

    func clearSession() {
        lock.withLock { stored = nil }
    }
}
