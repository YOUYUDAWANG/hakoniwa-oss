import Foundation
#if canImport(ActivityKit) && os(iOS)
import ActivityKit
#endif

struct BookTTSLiveIslandSummary: Equatable, Sendable {
    var bookId: Int
    var bookTitle: String
    var subtitle: String
    var speaker: String = "旁白"
    var linePreview: String = ""
    var isPlaying: Bool
    var progress: Double
    var deepLink: String
}

/// 书箱专属听书灵动岛与锁屏实时活动控制器（无其它空间信号争抢优先级）。
@MainActor
final class ShuxiLiveActivityManager {
    static let shared = ShuxiLiveActivityManager()

    #if canImport(ActivityKit) && os(iOS)
    private var activity: Activity<ShuxiListeningAttributes>?
    private var activeBookID: Int?
    #endif

    private init() {}

    func update(_ summary: BookTTSLiveIslandSummary?) {
        #if canImport(ActivityKit) && os(iOS) && !SHUXI_UNIT_TESTS
        guard ActivityAuthorizationInfo().areActivitiesEnabled else { return }
        guard let summary else {
            endCurrent()
            return
        }
        let state = ShuxiListeningAttributes.ContentState(
            chapterTitle: summary.subtitle,
            speaker: summary.speaker.isEmpty ? "旁白" : summary.speaker,
            linePreview: summary.linePreview,
            isPlaying: summary.isPlaying,
            progress: min(max(summary.progress, 0.01), 1.0)
        )
        if let current = activity, activeBookID == summary.bookId {
            Task { await current.update(ActivityContent(state: state, staleDate: Date().addingTimeInterval(1800))) }
            return
        }
        endCurrent()
        let attrs = ShuxiListeningAttributes(bookId: summary.bookId, bookTitle: summary.bookTitle)
        do {
            activity = try Activity.request(
                attributes: attrs,
                content: ActivityContent(state: state, staleDate: Date().addingTimeInterval(1800)),
                pushType: nil
            )
            activeBookID = summary.bookId
        } catch {
            activity = nil
            activeBookID = nil
        }
        #endif
    }

    private func endCurrent() {
        #if canImport(ActivityKit) && os(iOS) && !SHUXI_UNIT_TESTS
        guard let current = activity else { return }
        activity = nil
        activeBookID = nil
        Task { await current.end(nil, dismissalPolicy: .immediate) }
        #endif
    }
}
