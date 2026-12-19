import AppIntents
import Foundation

/// Bridge populated by the containing app (`YinqiStore`) at launch.
/// `AudioPlaybackIntent` / `LiveActivityIntent` executes inside the main app process,
/// allowing Lock Screen & Dynamic Island controls to drive playback without foregrounding the app.
@MainActor
final class YinqiLiveActivityActionBridge {
    static let shared = YinqiLiveActivityActionBridge()

    var onTogglePlay: (() -> Void)?
    var onNext: (() -> Void)?
    var onPrevious: (() -> Void)?
    var onToggleFavorite: (() -> Void)?
}

struct LiveActivityTogglePlayIntent: AudioPlaybackIntent, LiveActivityIntent {
    static var title: LocalizedStringResource = "播放或暂停"
    static var description = IntentDescription("在灵动岛或锁屏上切换 Tone 的播放与暂停状态。")
    static var openAppWhenRun: Bool = false

    func perform() async throws -> some IntentResult {
        await MainActor.run {
            YinqiLiveActivityActionBridge.shared.onTogglePlay?()
        }
        return .result()
    }
}

struct LiveActivityPreviousIntent: AudioPlaybackIntent, LiveActivityIntent {
    static var title: LocalizedStringResource = "上一首"
    static var description = IntentDescription("在灵动岛或锁屏上切换到上一首歌曲。")
    static var openAppWhenRun: Bool = false

    func perform() async throws -> some IntentResult {
        await MainActor.run {
            YinqiLiveActivityActionBridge.shared.onPrevious?()
        }
        return .result()
    }
}

struct LiveActivityNextIntent: AudioPlaybackIntent, LiveActivityIntent {
    static var title: LocalizedStringResource = "下一首"
    static var description = IntentDescription("在灵动岛或锁屏上切换到下一首歌曲。")
    static var openAppWhenRun: Bool = false

    func perform() async throws -> some IntentResult {
        await MainActor.run {
            YinqiLiveActivityActionBridge.shared.onNext?()
        }
        return .result()
    }
}

struct LiveActivityToggleFavoriteIntent: AudioPlaybackIntent, LiveActivityIntent {
    static var title: LocalizedStringResource = "喜欢当前歌曲"
    static var description = IntentDescription("在灵动岛或锁屏上收藏或取消收藏当前播放的歌曲。")
    static var openAppWhenRun: Bool = false

    func perform() async throws -> some IntentResult {
        await MainActor.run {
            YinqiLiveActivityActionBridge.shared.onToggleFavorite?()
        }
        return .result()
    }
}
