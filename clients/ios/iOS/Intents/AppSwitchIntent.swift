import AppIntents

/// 「快捷指令」里能选到的动作：记下 App 切换。
/// iPhone 不让应用自己看别的 App 在干什么，只能由你建一条「打开 / 关闭 App 时」的自动化来叫它。
enum AppSwitchChoice: String, AppEnum {
    case opened, closed

    static let typeDisplayRepresentation: TypeDisplayRepresentation = "打开还是关闭"
    static let caseDisplayRepresentations: [AppSwitchChoice: DisplayRepresentation] = [
        .opened: "打开了",
        .closed: "关闭了",
    ]
}

struct LogAppSwitchIntent: AppIntent {
    static let title: LocalizedStringResource = "记下 App 切换"
    static let description = IntentDescription("放在「打开或关闭 App 时」的自动化里用：箱庭会记下是哪个 App、什么时候。只记 App 的名字和时刻，不记里面的内容。")
    static let openAppWhenRun = false

    @Parameter(title: "App", description: "选「快捷指令输入」，或者直接写 App 的名字")
    var app: String

    @Parameter(title: "动作", default: .opened)
    var action: AppSwitchChoice

    static var parameterSummary: some ParameterSummary {
        Summary("记下 \(\.$app) \(\.$action)")
    }

    func perform() async throws -> some IntentResult {
        await AppSwitchLog.shared.record(app: app, action: action == .opened ? .opened : .closed)
        return .result()
    }
}
