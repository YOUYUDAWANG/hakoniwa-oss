import AppIntents
import Foundation

struct SpeakToNijikaIntent: AppIntent {
    static let title: LocalizedStringResource = "跟虹夏说"
    static let description = IntentDescription("打开虹夏的主对话并开始语音输入。")
    static let openAppWhenRun = true
    static let pendingAction = "quick-capture"
    static let didQueueAction = Notification.Name("hibi.didQueueControlAction")

    @MainActor
    func perform() async throws -> some IntentResult {
        UserDefaults(suiteName: SharedSpaceConstants.appGroupID)?
            .set(Self.pendingAction, forKey: "hibi.pendingControlAction")
        NotificationCenter.default.post(name: Self.didQueueAction, object: nil)
        return .result()
    }
}

/// iOS 端「箱庭」快捷指令集合，确保在快捷指令 App 中统一显示为「箱庭」。
struct HakoniwaPhoneShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(
            intent: SpeakToNijikaIntent(),
            phrases: [
                "用\(.applicationName)跟虹夏说",
                "在\(.applicationName)跟虹夏说话",
            ],
            shortTitle: "跟虹夏说",
            systemImageName: "mic"
        )
        AppShortcut(
            intent: LogApplePayIntent(),
            phrases: [
                "用\(.applicationName)记下刷卡交易",
                "把交易记进\(.applicationName)",
            ],
            shortTitle: "箱庭记下交易",
            systemImageName: "creditcard"
        )
        AppShortcut(
            intent: LogAppSwitchIntent(),
            phrases: [
                "用\(.applicationName)记下应用切换",
            ],
            shortTitle: "箱庭记下应用切换",
            systemImageName: "app.badge.checkmark"
        )
        AppShortcut(
            intent: QuickFeedClipboardOrScreenshotIntent(),
            phrases: [
                "把剪贴板投喂给\(.applicationName)",
                "把最新截图发给\(.applicationName)",
                "用\(.applicationName)秒投喂",
            ],
            shortTitle: "箱庭秒投喂",
            systemImageName: "sparkles.rectangle.stack"
        )
    }
}
