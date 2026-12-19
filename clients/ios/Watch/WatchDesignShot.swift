#if DEBUG
import SwiftUI
#if HIBI_UNIT_TESTS
@testable import Hibi
#endif

/// 设计验收用：模拟器里用环境变量摆出指定状态再截图（只在调试版编译）。
/// 例：`SIMCTL_CHILD_HK_STATE=rec,mark SIMCTL_CHILD_HK_TIME=10:06 xcrun simctl launch <设备> org.hakoniwa.hibi.watchkitapp`
enum WatchDesignShot {
    private static let env = ProcessInfo.processInfo.environment

    static var state: String? { env["HK_STATE"] }
    static var isActive: Bool { state != nil }
    static var page: Int { Int(env["HK_TAB"] ?? "") ?? 0 }
    static var forcedDimmed: Bool { env["HK_AOD"] != nil }
    static var battery: Int? { env["HK_BATT"].flatMap(Int.init) }
    static var faceStyle: WatchFaceStyle? { env["HK_FACE"].flatMap(WatchFaceStyle.init(rawValue:)) }
    /// `HK_WIDGETS=1`：不开表盘，改成把系统表盘上的小组件各种状态摆出来
    static var showsComplications: Bool { env["HK_WIDGETS"] != nil }

    static func date(_ real: Date) -> Date {
        guard let raw = env["HK_TIME"] else { return real }
        let parts = raw.split(separator: ":").compactMap { Int($0) }
        guard parts.count == 2 else { return real }
        return Calendar.current.date(bySettingHour: parts[0], minute: parts[1], second: 38, of: real) ?? real
    }
}

/// 把系统表盘上的小组件按槽位大小摆在黑底上看（真正上表盘的样子要到表上看）。
struct WatchComplicationPreviewPage: View {
    private func state(running: Bool, attention: Bool = false, flagged: Bool = false, schedule: String? = nil) -> HakoniwaComplicationState {
        HakoniwaComplicationState(WatchWidgetSnapshot(
            isRecording: running, since: nil, sentToday: 0, pendingTransfers: 0, flagged: flagged,
            updatedAt: Date(), needsAttention: attention,
            schedule: schedule.map { WatchSchedule(start: Date().addingTimeInterval(3600), expires: Date().addingTimeInterval(3600), allDay: false, detail: $0) }
        ))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                ForEach(Array([
                    state(running: true, flagged: true),
                    state(running: false),
                    state(running: false, attention: true),
                ].enumerated()), id: \.offset) { _, item in
                    HakoniwaComplicationMark(state: item)
                        .padding(3)
                        .frame(width: 40, height: 40)
                        .background(Color.white.opacity(0.10), in: Circle())
                }
                HakoniwaComplicationSun(state: state(running: true))
                    .frame(width: 16, height: 16)
            }
            HakoniwaRectangularComplication(state: state(running: true, schedule: "及川研组会汇报"))
                .padding(.horizontal, 8)
                .frame(maxWidth: .infinity, minHeight: 54, alignment: .leading)
                .background(Color.white.opacity(0.10), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            HakoniwaRectangularComplication(state: state(running: false, attention: true))
                .padding(.horizontal, 8)
                .frame(maxWidth: .infinity, minHeight: 54, alignment: .leading)
                .background(Color.white.opacity(0.10), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        }
        .padding(.horizontal, 19)
        .padding(.vertical, 24)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(Color.black.ignoresSafeArea())
        .ignoresSafeArea()
    }
}
#endif
