import AppIntents
import AppKit
import WidgetKit

enum MusicIntentAction: String, AppEnum {
    case toggle
    case next
    case previous

    static let typeDisplayRepresentation = TypeDisplayRepresentation(name: "播控动作")
    static let caseDisplayRepresentations: [MusicIntentAction: DisplayRepresentation] = [
        .toggle: "播放或暂停",
        .next: "下一首",
        .previous: "上一首",
    ]

    var sharedAction: MusicWidgetAction {
        switch self {
        case .toggle: return .toggle
        case .next: return .next
        case .previous: return .previous
        }
    }
}

/// 桌面小组件 & 控制中心播控指令：
/// 箱庭在后台运行时静默切歌/暂停，绝不抢当前窗口焦点；箱庭未打开时拉起听歌页。
struct HakoniwaMusicControlIntent: AppIntent {
    static let title: LocalizedStringResource = "控制箱庭音乐"
    static let description = IntentDescription("在桌面小组件或控制中心直接控制箱庭播放、暂停或切歌。")
    static let openAppWhenRun: Bool = false

    @Parameter(title: "动作")
    var action: MusicIntentAction

    init() {
        self.action = .toggle
    }

    init(action: MusicIntentAction) {
        self.action = action
    }

    func perform() async throws -> some IntentResult {
        let running = !NSRunningApplication.runningApplications(withBundleIdentifier: MusicWidgetConstants.hostBundleID).isEmpty
        MusicWidgetStore.shared.postCommand(action.sharedAction, notify: true)
        if !running, let url = URL(string: "yinqi://") {
            _ = await MainActor.run { NSWorkspace.shared.open(url) }
        }
        WidgetCenter.shared.reloadTimelines(ofKind: MusicWidgetConstants.widgetKind)
        if #available(macOS 26.0, *) {
            ControlCenter.shared.reloadAllControls()
        }
        return .result()
    }
}
