import Foundation
#if canImport(WidgetKit) && os(iOS)
import WidgetKit
#endif

/// 主应用、分享扩展（HibiShare）与桌面小组件（HibiWidget）共用的 App Group 桥梁。
enum SharedSpaceConstants {
    static let appGroupID = "group.org.hakoniwa.hibi"
    static let urlScheme = "hakoniwa"
    static let snapshotDefaultsKey = "widget.deskSnapshot.v1"
    static let credentialsFileName = "shared-credentials.json"
}

enum SharedDeepLinkRoute: String, Equatable, CaseIterable {
    case desk
    case chat
}

struct SharedCredentials: Codable, Equatable {
    var server: String
    var apiKey: String
    var sessionToken: String?
    var updatedAt: Date

    var normalizedServer: String {
        server.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    var hasSession: Bool {
        guard let token = sessionToken?.trimmingCharacters(in: .whitespacesAndNewlines) else { return false }
        return !token.isEmpty
    }

    var hasAPIKey: Bool {
        !apiKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }
}

final class SharedSpaceBridge {
    static let shared = SharedSpaceBridge()

    let containerURL: URL
    let defaults: UserDefaults

    init(containerURL: URL? = nil, defaults: UserDefaults? = nil) {
        if let containerURL {
            self.containerURL = containerURL
        } else if let groupURL = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: SharedSpaceConstants.appGroupID) {
            self.containerURL = groupURL
        } else {
            let fallback = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
                .appendingPathComponent("HibiSharedGroupFallback")
            self.containerURL = fallback
        }
        try? FileManager.default.createDirectory(at: self.containerURL, withIntermediateDirectories: true)
        self.defaults = defaults ?? UserDefaults(suiteName: SharedSpaceConstants.appGroupID) ?? .standard
    }

    private var credentialsURL: URL {
        containerURL.appendingPathComponent(SharedSpaceConstants.credentialsFileName)
    }

    // MARK: - 敏感凭证镜像（带首次解锁文件级加密保护）

    func saveCredentials(server: String, apiKey: String, sessionToken: String?, at: Date = Date()) {
        let cleanServer = server.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanKey = apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanSession = sessionToken?.trimmingCharacters(in: .whitespacesAndNewlines)
        let creds = SharedCredentials(
            server: cleanServer.isEmpty ? "https://hakoniwa.example.com" : cleanServer,
            apiKey: cleanKey,
            sessionToken: (cleanSession?.isEmpty == false) ? cleanSession : nil,
            updatedAt: at
        )
        guard let data = try? JSONEncoder().encode(creds) else { return }
        #if os(watchOS)
        try? data.write(to: credentialsURL, options: [.atomic])
        #else
        try? data.write(to: credentialsURL, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        #endif
    }

    func loadCredentials() -> SharedCredentials? {
        guard let data = try? Data(contentsOf: credentialsURL) else { return nil }
        return try? JSONDecoder().decode(SharedCredentials.self, from: data)
    }

    // MARK: - 轻台面快照镜像（供 WidgetKit 读取并刷新时间线）

    @discardableResult
    func saveDeskSnapshot(_ snapshot: SharedDeskWidgetSnapshot, reloadWidgets: Bool = true) -> Bool {
        let previous = loadDeskSnapshot()
        let changed = previous.map { !$0.hasSameContent(as: snapshot) } ?? true
        guard let data = try? JSONEncoder().encode(snapshot) else { return false }
        defaults.set(data, forKey: SharedSpaceConstants.snapshotDefaultsKey)
        if changed && reloadWidgets {
            #if canImport(WidgetKit) && os(iOS)
            WidgetCenter.shared.reloadAllTimelines()
            #endif
        }
        return changed
    }

    func loadDeskSnapshot() -> SharedDeskWidgetSnapshot? {
        guard let data = defaults.data(forKey: SharedSpaceConstants.snapshotDefaultsKey) else { return nil }
        return try? JSONDecoder().decode(SharedDeskWidgetSnapshot.self, from: data)
    }

    // MARK: - URL Scheme 路由解析 (hakoniwa://desk | chat | music)

    static func parseRoute(from url: URL) -> SharedDeepLinkRoute? {
        guard url.scheme?.lowercased() == SharedSpaceConstants.urlScheme else { return nil }
        let rawHost = (url.host ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let rawPath = url.path.trimmingCharacters(in: CharacterSet(charactersIn: "/ ")).lowercased()
        let target = rawHost.isEmpty ? rawPath : rawHost
        return SharedDeepLinkRoute(rawValue: target)
    }

    // MARK: - 日程时间简短格式化

    static func formatScheduleTime(startAt: String, allDay: Bool, now: Date = Date(), tz: TimeZone = .current, dateAllDay: Bool = false) -> String {
        SharedDeskWidgetSnapshot.formatScheduleTime(startAt: startAt, allDay: allDay, now: now, tz: tz, dateAllDay: dateAllDay)
    }
}
