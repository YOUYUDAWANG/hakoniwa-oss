import SwiftUI
import WidgetKit
#if HIBI_UNIT_TESTS
@testable import Hibi
#endif

struct SpaceDeskEntry: TimelineEntry {
    let date: Date
    let snapshot: SharedDeskWidgetSnapshot

    var scheduleTime: String? { snapshot.scheduleTime(at: date) }
    var scheduleNote: String? { snapshot.scheduleNote(at: date) }
}

struct SpaceDeskTimelineProvider: TimelineProvider {
    func placeholder(in context: Context) -> SpaceDeskEntry {
        SpaceDeskEntry(
            date: Date(),
            snapshot: SharedDeskWidgetSnapshot(
                reasonNote: "下午茶泡好了，等你忙完这阵过来看一眼。",
                pendingCount: 2,
                nextScheduleTitle: "及川研组会汇报",
                nextScheduleStartAt: ISO8601DateFormatter().string(from: Date().addingTimeInterval(3600)),
                nextScheduleEndAt: nil, nextScheduleAllDay: false, calendarNote: nil,
                nextScheduleLocation: "早稻田 63 号馆",
                herLine: "在台面守着",
                updatedAt: Date()
            )
        )
    }

    func getSnapshot(in context: Context, completion: @escaping (SpaceDeskEntry) -> Void) {
        let snap = SharedSpaceBridge.shared.loadDeskSnapshot() ?? .placeholder
        completion(SpaceDeskEntry(date: Date(), snapshot: snap))
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<SpaceDeskEntry>) -> Void) {
        let now = Date()
        let snap = SharedSpaceBridge.shared.loadDeskSnapshot() ?? .placeholder
        let entries = Self.entries(snapshot: snap, now: now)
        completion(Timeline(entries: entries, policy: .after(now.addingTimeInterval(20 * 60))))
    }

    static func entries(snapshot snap: SharedDeskWidgetSnapshot, now: Date) -> [SpaceDeskEntry] {
        // WidgetKit 可能晚于约定时间刷新：提前交给系统跨日和结束时的条目。
        snap.scheduleChangeDates(from: now).map { SpaceDeskEntry(date: $0, snapshot: snap) }
    }
}

struct HibiDeskWidgetView: View {
    var entry: SpaceDeskEntry
    var familyOverride: WidgetFamily? = nil
    @Environment(\.widgetFamily) private var family
    @Environment(\.colorScheme) private var colorScheme

    private var activeFamily: WidgetFamily { familyOverride ?? family }

    private var isLight: Bool { colorScheme == .light }

    private var canvasTop: Color {
        isLight
            ? Color(red: 0xFD / 255.0, green: 0xFC / 255.0, blue: 0xFA / 255.0)
            : Color(red: 0x1D / 255.0, green: 0x18 / 255.0, blue: 0x14 / 255.0)
    }

    private var canvasBottom: Color {
        isLight
            ? Color(red: 0xF5 / 255.0, green: 0xF2 / 255.0, blue: 0xEC / 255.0)
            : Color(red: 0x12 / 255.0, green: 0x11 / 255.0, blue: 0x10 / 255.0)
    }

    private var inkPrimary: Color {
        isLight
            ? Color(red: 0x1A / 255.0, green: 0x19 / 255.0, blue: 0x17 / 255.0)
            : Color(red: 1.0, green: 0.992, blue: 0.973)
    }

    private var inkSecondary: Color {
        isLight
            ? Color(red: 0x4E / 255.0, green: 0x49 / 255.0, blue: 0x42 / 255.0)
            : Color(red: 1.0, green: 0.980, blue: 0.945).opacity(0.84)
    }

    private var inkMuted: Color {
        isLight
            ? Color(red: 0x70 / 255.0, green: 0x6A / 255.0, blue: 0x62 / 255.0)
            : Color(red: 1.0, green: 0.972, blue: 0.922).opacity(0.72)
    }

    private var pillSurface: Color {
        isLight ? Color.black.opacity(0.06) : Color.white.opacity(0.13)
    }

    private var accent: Color {
        isLight
            ? Color(red: 0.72, green: 0.43, blue: 0.08)
            : Color(red: 0.93, green: 0.66, blue: 0.30)
    }

    private var displayNote: String {
        if let note = entry.snapshot.reasonNote?.trimmingCharacters(in: .whitespacesAndNewlines), !note.isEmpty {
            return note
        }
        if let line = entry.snapshot.herLine?.trimmingCharacters(in: .whitespacesAndNewlines), !line.isEmpty {
            return line
        }
        return entry.scheduleNote == nil ? "现在没有等你的事。" : "打开箱庭看看。"
    }

    var body: some View {
        Group {
            switch activeFamily {
            case .systemMedium:
                mediumContent
            case .accessoryCircular:
                accessoryCircularContent
            case .accessoryRectangular:
                accessoryRectangularContent
            case .accessoryInline:
                accessoryInlineContent
            default:
                smallContent
            }
        }
        .widgetURL(URL(string: "hakoniwa://desk"))
        .containerBackground(for: .widget) {
            switch activeFamily {
            case .accessoryCircular, .accessoryRectangular, .accessoryInline:
                AccessoryWidgetBackground()
            default:
                LinearGradient(
                    colors: [canvasTop, canvasBottom],
                    startPoint: .topTrailing,
                    endPoint: .bottomLeading
                )
            }
        }
    }

    // MARK: - 小尺寸 (.systemSmall)

    private var smallContent: some View {
        VStack(alignment: .leading, spacing: 8) {
            topHeaderRow

            Text(displayNote)
                .font(.system(size: 13.5, weight: .medium))
                .tracking(-0.2)
                .foregroundStyle(inkPrimary)
                .lineLimit(3)
                .frame(maxWidth: .infinity, alignment: .leading)

            Spacer(minLength: 2)

            scheduleLine(compact: true)
        }
    }

    // MARK: - 中尺寸 (.systemMedium)

    private var mediumContent: some View {
        VStack(alignment: .leading, spacing: 8) {
            topHeaderRow

            Text(displayNote)
                .font(.system(size: 14.5, weight: .medium))
                .tracking(-0.2)
                .foregroundStyle(inkPrimary)
                .lineLimit(2)
                .frame(maxWidth: .infinity, alignment: .leading)

            Spacer(minLength: 2)

            HStack(alignment: .center, spacing: 10) {
                scheduleLine(compact: false)

                Spacer(minLength: 4)

                HStack(spacing: 6) {
                    Link(destination: URL(string: "hakoniwa://chat")!) {
                        HStack(spacing: 4) {
                            Image(systemName: "bubble.left")
                                .font(.system(size: 11.5, weight: .semibold))
                                .widgetAccentable()
                            Text("对话")
                                .font(.system(size: 12.5, weight: .semibold))
                        }
                        .foregroundStyle(inkPrimary)
                        .padding(.horizontal, 12)
                        .frame(minHeight: 38)
                        .background(pillSurface, in: Capsule())
                    }

                    Link(destination: URL(string: "hakoniwa://quick-capture")!) {
                        HStack(spacing: 4) {
                            Image(systemName: "waveform.and.mic")
                                .font(.system(size: 11.5, weight: .semibold))
                                .foregroundStyle(accent)
                                .widgetAccentable()
                            Text("闪念")
                                .font(.system(size: 12.5, weight: .semibold))
                                .foregroundStyle(inkPrimary)
                        }
                        .padding(.horizontal, 12)
                        .frame(minHeight: 38)
                        .background(pillSurface, in: Capsule())
                    }
                }
            }
        }
    }

    // MARK: - 锁屏微组件（未解锁自动遮蔽私密日程/留言，零焦虑不报待办数字）

    private var accessoryCircularContent: some View {
        ZStack {
            Circle()
                .strokeBorder(.primary.opacity(0.22), lineWidth: 1.5)
            VStack(spacing: 3) {
                Circle()
                    .fill(.primary)
                    .frame(width: 8, height: 8)
                    .widgetAccentable()
                Text("箱庭")
                    .font(.system(size: 10.5, weight: .semibold))
            }
        }
        .widgetURL(URL(string: "hakoniwa://chat"))
    }

    private var accessoryRectangularContent: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(spacing: 5) {
                Circle()
                    .fill(.primary)
                    .frame(width: 5.5, height: 5.5)
                    .widgetAccentable()
                Text("箱庭")
                    .font(.system(size: 12, weight: .semibold))
                if entry.snapshot.pendingCount > 0 {
                    Text("· 有事可看")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(.secondary)
                }
            }
            if let time = entry.scheduleTime, let title = entry.snapshot.nextScheduleTitle, !title.isEmpty {
                let prefix = "\(time) "
                Text(prefix + title)
                    .font(.system(size: 12.5, weight: .medium).monospacedDigit())
                    .lineLimit(1)
                    .privacySensitive()
            } else {
                Text(entry.scheduleNote ?? displayNote)
                    .font(.system(size: 12))
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
                    .privacySensitive()
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var accessoryInlineContent: some View {
        Group {
            if let time = entry.scheduleTime, !time.isEmpty,
               let title = entry.snapshot.nextScheduleTitle, !title.isEmpty {
                Text("箱庭 · \(time) \(title)")
                    .privacySensitive()
            } else if entry.snapshot.pendingCount > 0 {
                Text("箱庭 · 有事可看")
            } else {
                Text("箱庭")
            }
        }
    }

    // MARK: - 子视图

    private var topHeaderRow: some View {
        HStack(spacing: 6) {
            Circle()
                .fill(accent)
                .frame(width: 6, height: 6)
                .widgetAccentable()

            Text("箱庭")
                .font(.system(size: 12, weight: .semibold))
                .tracking(-0.2)
                .foregroundStyle(inkSecondary)

            Spacer(minLength: 4)

            if entry.snapshot.pendingCount > 0 {
                Text("有事可看")
                    .font(.system(size: 10.5, weight: .semibold))
                    .foregroundStyle(accent)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 2.5)
                    .background(pillSurface, in: Capsule())
                    .widgetAccentable()
            }
        }
    }

    @ViewBuilder
    private func scheduleLine(compact: Bool) -> some View {
        if let time = entry.scheduleTime, let title = entry.snapshot.nextScheduleTitle, !title.isEmpty {
            HStack(spacing: 5) {
                Text(time)
                    .font(.system(size: 11.5, weight: .semibold).monospacedDigit())
                    .foregroundStyle(accent)
                    .widgetAccentable()
                Text(title)
                    .font(.system(size: 11.5, weight: .regular))
                    .foregroundStyle(inkSecondary)
                    .lineLimit(1)
            }
        } else {
            Text(entry.scheduleNote ?? (compact ? "近期无日程" : "接下来没有排定的日程"))
                .font(.system(size: 11.5))
                .foregroundStyle(inkMuted)
                .lineLimit(1)
        }
    }
}

// MARK: - 继续阅读小组件（主屏小/中 + 锁屏矩形/圆形，一键直达当前读到的那一页）

#if !HIBI_UNIT_TESTS
@main
struct HibiWidgetBundle: WidgetBundle {
    var body: some Widget {
        HibiDeskWidget()
        #if canImport(ActivityKit)
        HakoniwaLiveActivityWidget()
        #endif
        if #available(iOS 18.0, *) {
            HakoniwaQuickCaptureControl()
            HakoniwaWatchBookmarkControl()
        }
    }
}

struct HibiDeskWidget: Widget {
    let kind: String = "HibiDeskWidget"

    var body: some WidgetConfiguration {
        StaticConfiguration(kind: kind, provider: SpaceDeskTimelineProvider()) { entry in
            HibiDeskWidgetView(entry: entry)
        }
        .configurationDisplayName("箱庭台面")
        .description("查看箱庭摘要与下一项日程，支持主屏与锁屏小组件。")
        .supportedFamilies([.systemSmall, .systemMedium, .accessoryCircular, .accessoryRectangular, .accessoryInline])
    }
}
#endif
