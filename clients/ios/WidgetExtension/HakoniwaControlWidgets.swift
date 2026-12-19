import AppIntents
import SwiftUI
import WidgetKit

/// 控制中心 / 锁屏底角 / iPhone 17 Pro 操作按钮：一秒闪念投喂入口
struct OpenQuickCaptureControlIntent: AppIntent {
    static let title: LocalizedStringResource = "箱庭一秒闪念"
    static let description = IntentDescription("立即打开箱庭台面语音/文字输入，随时记录或发起对话。")
    static let openAppWhenRun: Bool = true

    func perform() async throws -> some IntentResult {
        UserDefaults(suiteName: SharedSpaceConstants.appGroupID)?.set("quick-capture", forKey: "hibi.pendingControlAction")
        return .result()
    }
}

/// 控制中心 / 锁屏底角 / 操作按钮：给手表当前正在录的片段打秒级重点书签
struct BookmarkWatchNowControlIntent: AppIntent {
    static let title: LocalizedStringResource = "箱庭标记此刻"
    static let description = IntentDescription("给手表上现在这一段做个标记。")
    static let openAppWhenRun: Bool = true

    func perform() async throws -> some IntentResult {
        UserDefaults(suiteName: SharedSpaceConstants.appGroupID)?.set("bookmark-watch", forKey: "hibi.pendingControlAction")
        return .result()
    }
}

@available(iOS 18.0, *)
struct HakoniwaQuickCaptureControl: ControlWidget {
    static let kind = "org.hakoniwa.hibi.control.quick-capture"

    var body: some ControlWidgetConfiguration {
        StaticControlConfiguration(kind: Self.kind) {
            ControlWidgetButton(action: OpenQuickCaptureControlIntent()) {
                Label("箱庭闪念", systemImage: "waveform.and.mic")
            }
        }
        .displayName("箱庭一秒闪念")
        .description("从控制中心或锁屏一秒拉起箱庭，语音或文字快速输入。")
    }
}

@available(iOS 18.0, *)
struct HakoniwaWatchBookmarkControl: ControlWidget {
    static let kind = "org.hakoniwa.hibi.control.watch-bookmark"

    var body: some ControlWidgetConfiguration {
        StaticControlConfiguration(kind: Self.kind) {
            ControlWidgetButton(action: BookmarkWatchNowControlIntent()) {
                Label("标此刻", systemImage: "sparkle")
            }
        }
        .displayName("箱庭标记此刻")
        .description("给手表上现在这一段做个标记。")
    }
}
