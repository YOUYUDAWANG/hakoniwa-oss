import SwiftUI
import WidgetKit

struct HakoniwaMusicWidget: Widget {
    let kind = MusicWidgetConstants.widgetKind

    var body: some WidgetConfiguration {
        StaticConfiguration(kind: kind, provider: HakoniwaMusicProvider()) { entry in
            HakoniwaMusicWidgetView(entry: entry)
        }
        .configurationDisplayName("箱庭听歌")
        .description("在桌面与通知中心显示正在听的歌，并直接控制播放与切歌。")
        .supportedFamilies([.systemSmall, .systemMedium])
        .contentMarginsDisabled()
    }
}

@available(macOS 26.0, *)
struct MusicToggleControlValue: Sendable {
    let isPlaying: Bool
    let title: String
}

@available(macOS 26.0, *)
struct MusicToggleControlProvider: ControlValueProvider {
    var previewValue: MusicToggleControlValue {
        MusicToggleControlValue(isPlaying: true, title: "星座になれたら")
    }

    func currentValue() async throws -> MusicToggleControlValue {
        let snap = MusicWidgetStore.shared.loadSnapshot()
        let title = snap.hasSong && !snap.title.isEmpty ? snap.title : "听歌"
        return MusicToggleControlValue(isPlaying: snap.effectivePlaying, title: title)
    }
}

@available(macOS 26.0, *)
struct HakoniwaMusicToggleControl: ControlWidget {
    static let kind = MusicWidgetConstants.toggleControlKind

    var body: some ControlWidgetConfiguration {
        StaticControlConfiguration(kind: Self.kind, provider: MusicToggleControlProvider()) { value in
            ControlWidgetButton(action: HakoniwaMusicControlIntent(action: .toggle)) {
                Label(
                    value.title,
                    systemImage: value.isPlaying ? "pause.fill" : "play.fill"
                )
            }
            .tint(Color(red: 0.941, green: 0.682, blue: 0.322))
        }
        .displayName("箱庭播放/暂停")
        .description("在控制中心或菜单栏一键播放或暂停箱庭音乐。")
    }
}

@available(macOS 26.0, *)
struct HakoniwaMusicNextControl: ControlWidget {
    static let kind = MusicWidgetConstants.nextControlKind

    var body: some ControlWidgetConfiguration {
        StaticControlConfiguration(kind: Self.kind) {
            ControlWidgetButton(action: HakoniwaMusicControlIntent(action: .next)) {
                Label("下一首", systemImage: "forward.fill")
            }
            .tint(Color(red: 0.941, green: 0.682, blue: 0.322))
        }
        .displayName("箱庭下一首")
        .description("在控制中心或菜单栏一键切到下一首歌。")
    }
}

@main
struct HakoniwaWidgetBundle: WidgetBundle {
    var body: some Widget {
        HakoniwaMusicWidget()
        if #available(macOS 26.0, *) {
            HakoniwaMusicToggleControl()
            HakoniwaMusicNextControl()
        }
    }
}
