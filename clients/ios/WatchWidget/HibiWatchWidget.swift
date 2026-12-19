import SwiftUI
import WidgetKit

struct WatchCaptureEntry: TimelineEntry {
    let date: Date
    let snap: WatchWidgetSnapshot
}

struct WatchCaptureTimelineProvider: TimelineProvider {
    func placeholder(in context: Context) -> WatchCaptureEntry {
        let now = Date()
        return WatchCaptureEntry(
            date: now,
            snap: WatchWidgetSnapshot(
                isRecording: true,
                since: now.addingTimeInterval(-1800),
                sentToday: 3,
                pendingTransfers: 0,
                flagged: false,
                updatedAt: now,
                schedule: WatchSchedule(start: now.addingTimeInterval(3600), expires: now.addingTimeInterval(3600), allDay: false, detail: "组会")
            )
        )
    }

    func getSnapshot(in context: Context, completion: @escaping (WatchCaptureEntry) -> Void) {
        let now = Date()
        let snap = context.isPreview ? placeholder(in: context).snap : WatchComplicationStore.shared.load()
        completion(WatchCaptureEntry(date: now, snap: snap))
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<WatchCaptureEntry>) -> Void) {
        let now = Date()
        let snap = WatchComplicationStore.shared.load()
        let dates = [now] + (snap.schedule?.boundaryDates(after: now) ?? [])
        let entries = dates.map { WatchCaptureEntry(date: $0, snap: snap) }
        completion(Timeline(entries: entries, policy: .after(now.addingTimeInterval(30 * 60))))
    }
}

/// 系统表盘上的箱庭小组件。全尺寸没有话筒图标，也没有「录音」「采集」字样。
struct HibiWatchComplicationView: View {
    var entry: WatchCaptureEntry
    @Environment(\.widgetFamily) private var family

    private var state: HakoniwaComplicationState { HakoniwaComplicationState(entry.snap, at: entry.date) }

    /// 点一下只是回到箱庭的表盘，不会自己开始或停下
    private var targetURL: URL? { URL(string: "hakoniwa-watch://face") }

    var body: some View {
        Group {
            switch family {
            case .accessoryCircular:
                HakoniwaComplicationMark(state: state)
                    .padding(3)
            case .accessoryCorner:
                HakoniwaComplicationSun(state: state)
                    .padding(5)
                    .widgetLabel {
                        Text(state.line ?? "箱庭")
                    }
                    .accessibilityLabel(state.accessibilityLabel)
            case .accessoryInline:
                Label(
                    state.line ?? "箱庭",
                    systemImage: state.attention ? "exclamationmark.circle" : (state.running ? "circle.fill" : "circle")
                )
                .accessibilityLabel(state.accessibilityLabel)
            default:
                HakoniwaRectangularComplication(state: state)
            }
        }
        .widgetURL(targetURL)
        .containerBackground(for: .widget) {
            Color.clear
        }
    }
}

struct HibiWatchWidget: Widget {
    let kind: String = "HibiWatchWidget"

    var body: some WidgetConfiguration {
        StaticConfiguration(kind: kind, provider: WatchCaptureTimelineProvider()) { entry in
            HibiWatchComplicationView(entry: entry)
        }
        .configurationDisplayName("箱庭")
        .description("悬日与庭石。点一下回到箱庭的表盘。")
        .supportedFamilies([
            .accessoryCircular,
            .accessoryCorner,
            .accessoryRectangular,
            .accessoryInline,
        ])
    }
}

/// 单独提供对讲入口，原有表盘入口不改变麦克风状态。
struct WristTalkWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "HibiWristTalk", provider: WatchCaptureTimelineProvider()) { _ in
            Button(intent: TalkToNijikaWatchIntent()) {
                Image(systemName: "waveform")
                    .font(.title2)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .contentShape(Circle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("跟虹夏说")
            .containerBackground(for: .widget) { Color.clear }
        }
        .configurationDisplayName("跟虹夏说")
        .description("点一下开始单句对讲。")
        .supportedFamilies([.accessoryCircular])
    }
}

@available(watchOS 26.0, *)
struct OpenHakoniwaControlWidget: ControlWidget {
    let kind: String = "org.hakoniwa.hibi.watch.control.open"

    var body: some ControlWidgetConfiguration {
        StaticControlConfiguration(kind: kind) {
            ControlWidgetButton(action: OpenHakoniwaWatchIntent()) {
                Label("打开箱庭", systemImage: "sun.max.fill")
            }
        }
        .displayName("打开箱庭")
        .description("一键切回箱庭「悬日」表盘。")
    }
}

@available(watchOS 26.0, *)
struct TalkToNijikaControlWidget: ControlWidget {
    let kind: String = "org.hakoniwa.hibi.watch.control.talk"

    var body: some ControlWidgetConfiguration {
        StaticControlConfiguration(kind: kind) {
            ControlWidgetButton(action: TalkToNijikaWatchIntent()) {
                Label("跟虹夏说", systemImage: "waveform")
            }
        }
        .displayName("跟虹夏说")
        .description("按一下直接开口跟虹夏说话。")
    }
}

@available(watchOS 26.0, *)
struct MarkHakoniwaControlWidget: ControlWidget {
    let kind: String = "org.hakoniwa.hibi.watch.control.mark"

    var body: some ControlWidgetConfiguration {
        StaticControlConfiguration(kind: kind) {
            ControlWidgetButton(action: HakoniwaWatchCaptureIntent()) {
                Label("标记此刻", systemImage: "sparkle")
            }
        }
        .displayName("标记此刻")
        .description("录音时标记刚才，否则口述一条速记。")
    }
}

@main
struct HibiWatchWidgetBundle: WidgetBundle {
    var body: some Widget {
        HibiWatchWidget()
        WristTalkWidget()
        if #available(watchOS 26.0, *) {
            OpenHakoniwaControlWidget()
            TalkToNijikaControlWidget()
            MarkHakoniwaControlWidget()
        }
    }
}
