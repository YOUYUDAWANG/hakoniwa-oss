#if os(watchOS)
import AppIntents
import Foundation
import WatchKit

/// 手表实体左侧橙色操作按钮（Action Button）、控制中心（watchOS 26+ ControlWidget）与快捷指令共享的动作路由。
/// 经 App Group 落盘 + 进程内实时回调双通道传递，确保从 Widget Extension 或主 App 触发都能毫秒级响应。
enum WatchActionCommand: String, Sendable {
    case openFace = "open_face"
    case startTalk = "start_talk"
    case captureOrMark = "capture_or_mark"
}

enum WatchActionBridge {
    private static let cmdKey = "watch.actionBridge.command.v1"
    private static let tsKey = "watch.actionBridge.ts.v1"

    @MainActor
    static var onAction: ((WatchActionCommand) -> Void)?

    private static var defaults: UserDefaults {
        UserDefaults(suiteName: WatchComplicationConstants.appGroupID) ?? .standard
    }

    @MainActor
    static func request(_ cmd: WatchActionCommand) {
        if let handler = onAction {
            defaults.removeObject(forKey: cmdKey)
            defaults.removeObject(forKey: tsKey)
            handler(cmd)
            return
        }
        defaults.set(cmd.rawValue, forKey: cmdKey)
        defaults.set(Date().timeIntervalSince1970, forKey: tsKey)
    }

    @MainActor
    static func consumePending(now: Date = Date()) -> WatchActionCommand? {
        guard let raw = defaults.string(forKey: cmdKey),
              let cmd = WatchActionCommand(rawValue: raw) else {
            return nil
        }
        let ts = defaults.double(forKey: tsKey)
        defaults.removeObject(forKey: cmdKey)
        defaults.removeObject(forKey: tsKey)
        guard ts > 0, now.timeIntervalSince1970 - ts <= 12.0 else {
            return nil
        }
        return cmd
    }
}

/// 1) 左侧操作按钮 / 控制中心 / 快捷指令：一键打开箱庭表盘（不改变 24h 录音状态）。
struct OpenHakoniwaWatchIntent: AppIntent {
    static let title: LocalizedStringResource = "打开箱庭"
    static let description = IntentDescription("一键回到箱庭「悬日」表盘。")
    static let openAppWhenRun: Bool = true

    init() {}

    @MainActor
    func perform() async throws -> some IntentResult {
        WatchActionBridge.request(.openFace)
        return .result()
    }
}

/// 2) 左侧操作按钮 / 控制中心 / 快捷指令：一键打开箱庭并立刻开始听你跟虹夏说话（零额外点击、零误触）。
struct TalkToNijikaWatchIntent: AppIntent {
    static let title: LocalizedStringResource = "跟虹夏说"
    static let description = IntentDescription("打开箱庭并立刻收音跟虹夏对话。")
    static let openAppWhenRun: Bool = true

    init() {}

    @MainActor
    func perform() async throws -> some IntentResult {
        WatchActionBridge.request(.startTalk)
        return .result()
    }
}

/// 3) 左侧操作按钮 / 控制中心 / 快捷指令：标记此刻或单句速记。
struct HakoniwaWatchCaptureIntent: AppIntent {
    static let title: LocalizedStringResource = "箱庭 · 标记此刻"
    static let description = IntentDescription("录音时标记刚才，否则口述一条速记。")
    static let openAppWhenRun: Bool = true

    init() {}

    @MainActor
    func perform() async throws -> some IntentResult {
        WatchActionBridge.request(.captureOrMark)
        return .result()
    }
}
#endif
