import AppKit
import Foundation

/// 箱庭 Mac 客户端原生功能模块统一协议。
/// 新模块只需实现此协议并在 HKModuleManager 中注册，即可获得独立启停、开关持久化与状态汇聚能力。
protocol HKNativeModule: AnyObject {
    var id: String { get }
    var title: String { get }
    var defaultEnabled: Bool { get }
    var isRunning: Bool { get }
    func start()
    func stop()
}

final class HKModuleManager: ObservableObject {
    static let shared = HKModuleManager()

    @Published private(set) var enabledMap: [String: Bool] = [:]
    private(set) var modules: [HKNativeModule] = []

    /// 供 AppDelegate 注入：点击面板「打开箱庭」时唤起主窗口。
    var onOpenMainWindow: (() -> Void)?
    /// 供 ShellWindowController 注入：把本机电脑信息 JSON 推给箱庭网页。
    var onSystemInfoSnapshot: (([String: Any]) -> Void)?

    private let defaultsPrefix = "hk.module.enabled."

    func register(_ module: HKNativeModule) {
        guard !modules.contains(where: { $0.id == module.id }) else { return }
        modules.append(module)
        let enabled = readSavedEnabled(for: module)
        enabledMap[module.id] = enabled
        if enabled {
            module.start()
        }
    }

    func isEnabled(_ id: String) -> Bool {
        if let v = enabledMap[id] { return v }
        if let m = modules.first(where: { $0.id == id }) {
            return readSavedEnabled(for: m)
        }
        return false
    }

    func setEnabled(_ id: String, _ enabled: Bool) {
        guard let m = modules.first(where: { $0.id == id }) else { return }
        UserDefaults.standard.set(enabled, forKey: defaultsPrefix + id)
        enabledMap[id] = enabled
        if enabled {
            if !m.isRunning { m.start() }
        } else {
            if m.isRunning { m.stop() }
        }
    }

    func toggle(_ id: String) {
        setEnabled(id, !isEnabled(id))
    }

    func stopAll() {
        for m in modules where m.isRunning {
            m.stop()
        }
    }

    func modulesPayload() -> [[String: Any]] {
        modules.map { m in
            [
                "id": m.id,
                "title": m.title,
                "enabled": isEnabled(m.id),
                "running": m.isRunning,
            ]
        }
    }

    private func readSavedEnabled(for module: HKNativeModule) -> Bool {
        let key = defaultsPrefix + module.id
        if UserDefaults.standard.object(forKey: key) != nil {
            return UserDefaults.standard.bool(forKey: key)
        }
        return module.defaultEnabled
    }
}
