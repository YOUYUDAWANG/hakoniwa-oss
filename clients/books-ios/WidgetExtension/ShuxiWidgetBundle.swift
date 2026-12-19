import SwiftUI
import WidgetKit
#if canImport(ActivityKit) && os(iOS)
import ActivityKit
#endif

@main
struct ShuxiWidgetBundle: WidgetBundle {
    var body: some Widget {
        ShuxiContinueWidget()
        #if canImport(ActivityKit) && os(iOS)
        ShuxiListeningLiveActivity()
        #endif
    }
}

struct ShuxiReadingEntry: TimelineEntry {
    let date: Date
    let snapshot: SharedReadingWidgetSnapshot?
}

struct ShuxiReadingProvider: TimelineProvider {
    func placeholder(in context: Context) -> ShuxiReadingEntry {
        ShuxiReadingEntry(
            date: Date(),
            snapshot: SharedReadingWidgetSnapshot(
                bookId: 0, title: "继续上次阅读", authors: "书箱",
                chapterTitle: "第一章", fraction: 0.32, coverFileName: nil, updatedAt: Date()
            )
        )
    }

    func getSnapshot(in context: Context, completion: @escaping (ShuxiReadingEntry) -> Void) {
        completion(ShuxiReadingEntry(date: Date(), snapshot: ShuxiSharedBridge.shared.loadReadingSnapshot()))
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<ShuxiReadingEntry>) -> Void) {
        let now = Date()
        let entry = ShuxiReadingEntry(date: now, snapshot: ShuxiSharedBridge.shared.loadReadingSnapshot())
        completion(Timeline(entries: [entry], policy: .after(now.addingTimeInterval(30 * 60))))
    }
}

struct ShuxiContinueWidget: Widget {
    let kind = "org.hakoniwa.shuxi.continue"

    var body: some WidgetConfiguration {
        StaticConfiguration(kind: kind, provider: ShuxiReadingProvider()) { entry in
            ShuxiContinueWidgetView(entry: entry)
        }
        .configurationDisplayName("书箱 · 继续阅读")
        .description("一键回到最近在读或听读的章节。")
        .supportedFamilies([.systemSmall, .systemMedium, .accessoryRectangular])
    }
}

private struct ShuxiContinueWidgetView: View {
    let entry: ShuxiReadingEntry
    @Environment(\.widgetFamily) private var family

    private var deepLink: URL {
        if let id = entry.snapshot?.bookId, id > 0 {
            return URL(string: "shuxi://book/\(id)")!
        }
        return URL(string: "shuxi://shelf")!
    }

    private var cover: UIImage? {
        guard let fn = entry.snapshot?.coverFileName, !fn.isEmpty else { return nil }
        let url = ShuxiSharedBridge.shared.readingCoverURL(fileName: fn)
        return (try? Data(contentsOf: url)).flatMap(UIImage.init(data:))
    }

    var body: some View {
        HStack(spacing: 12) {
            if family == .systemMedium, let cover {
                Image(uiImage: cover)
                    .resizable()
                    .scaledToFill()
                    .frame(width: 56, height: 84)
                    .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
            }
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 4) {
                    Image(systemName: "headphones").font(.caption2)
                    Text("书箱")
                        .font(.caption2.weight(.semibold))
                    Spacer()
                    if let snap = entry.snapshot {
                        Text(snap.percentText).font(.caption2.monospacedDigit())
                    }
                }
                .foregroundStyle(.secondary)
                Text(entry.snapshot?.title ?? "打开书箱听书")
                    .font(.subheadline.weight(.semibold))
                    .lineLimit(2)
                if let ch = entry.snapshot?.chapterTitle, !ch.isEmpty {
                    Text(ch).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .widgetURL(deepLink)
        .containerBackground(for: .widget) { Color(.systemBackground) }
    }
}

#if canImport(ActivityKit) && os(iOS)
struct ShuxiListeningLiveActivity: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: ShuxiListeningAttributes.self) { context in
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Label(context.attributes.bookTitle, systemImage: "headphones")
                        .font(.subheadline.weight(.semibold))
                        .lineLimit(1)
                    Spacer()
                    Text(context.state.speaker)
                        .font(.caption.weight(.medium))
                        .foregroundStyle(.orange)
                }
                if !context.state.linePreview.isEmpty {
                    Text(context.state.linePreview)
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                        .lineLimit(2)
                }
                ProgressView(value: context.state.progress)
                    .tint(.orange)
            }
            .padding(14)
            .widgetURL(URL(string: "shuxi://nowplaying")!)
        } dynamicIsland: { context in
            DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    Text(context.attributes.bookTitle).font(.caption.weight(.semibold)).lineLimit(1)
                }
                DynamicIslandExpandedRegion(.trailing) {
                    Text(context.state.speaker).font(.caption2).foregroundStyle(.orange)
                }
                DynamicIslandExpandedRegion(.bottom) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(context.state.linePreview.isEmpty ? context.state.chapterTitle : context.state.linePreview)
                            .font(.caption)
                            .lineLimit(2)
                        ProgressView(value: context.state.progress).tint(.orange)
                    }
                }
            } compactLeading: {
                Image(systemName: context.state.isPlaying ? "waveform" : "headphones")
                    .foregroundStyle(.orange)
            } compactTrailing: {
                Text("\(Int((context.state.progress * 100).rounded()))%")
                    .font(.caption2.monospacedDigit())
            } minimal: {
                Image(systemName: "headphones").foregroundStyle(.orange)
            }
            .widgetURL(URL(string: "shuxi://nowplaying")!)
        }
    }
}
#endif
