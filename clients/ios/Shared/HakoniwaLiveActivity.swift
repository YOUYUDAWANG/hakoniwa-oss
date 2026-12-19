import Foundation

/// 锁屏与灵动岛展示模式（2026-12-01 升级，ref）：
/// - 录音/采集相关字眼继续严格隐蔽（ref）；
/// - 平时不常驻灵动岛（ref），仅在工坊运行/待拍板、专注/出门倒计时、画桌/曲绘生图或虹夏长思考时点亮。
enum LiveSurfaceMode: String, Codable, Hashable, CaseIterable {
    case standby      // 空闲时不常驻灵动岛（用户 2026-11-26 拍板）
    case working      // 虹夏后台整理
    case depart       // 准备出门倒计时
    case focus        // 陪你一起做
    case windDown     // 睡前收尾
    case needsLook    // 有件事要你看一眼
    case workshop     // T3 工坊任务进度与待拍板
    case generating   // 画桌 / 曲绘生图进度
    case listening    // 后台听书进度与当前角色

    var publicSubtitle: String? {
        switch self {
        case .standby: return nil
        case .working: return "虹夏在整理…"
        case .depart: return "准备出门"
        case .focus: return "专注进行中"
        case .windDown: return "今晚先收个尾"
        case .needsLook: return "有件事要你看一眼"
        case .workshop: return "工坊运行中"
        case .generating: return "正在生成新图"
        case .listening: return "正在听书"
        }
    }

    var defaultTitle: String {
        switch self {
        case .standby: return "箱庭"
        case .working: return "虹夏在整理"
        case .depart: return "准备出门"
        case .focus: return "专注中"
        case .windDown: return "睡前收尾"
        case .needsLook: return "箱庭"
        case .workshop: return "工坊"
        case .generating: return "生图中"
        case .listening: return "听书中"
        }
    }
}

#if canImport(ActivityKit) && os(iOS)
import ActivityKit

/// 手机端灵动岛与锁屏实时状态（复用 `HibiWidget` 扩展，零新增 Bundle ID）。
/// 仅在有真实高频活动（T3 工坊 / 专注出门 / 虹夏长思考与生图）时点亮，全部结束后自动收岛。
struct HakoniwaCaptureAttributes: ActivityAttributes {
    struct ContentState: Codable, Hashable {
        var mode: LiveSurfaceMode
        var isRunning: Bool
        var targetDate: Date?
        var needsAttention: Bool
        var title: String?
        var subtitle: String?
        var sessionKind: String?
        var activeSessionID: String?
        var deepLink: String?
        var progress: Double?
        var badgeCount: Int?

        init(
            mode: LiveSurfaceMode,
            isRunning: Bool,
            targetDate: Date? = nil,
            needsAttention: Bool = false,
            title: String? = nil,
            subtitle: String? = nil,
            sessionKind: String? = nil,
            activeSessionID: String? = nil,
            deepLink: String? = nil,
            progress: Double? = nil,
            badgeCount: Int? = nil
        ) {
            self.mode = mode
            self.isRunning = isRunning
            self.targetDate = targetDate
            self.needsAttention = needsAttention
            self.title = title
            self.subtitle = subtitle
            self.sessionKind = sessionKind
            self.activeSessionID = activeSessionID
            self.deepLink = deepLink
            self.progress = progress
            self.badgeCount = badgeCount
        }

        var displayTitle: String {
            let clean = (title ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            return clean.isEmpty ? mode.defaultTitle : clean
        }

        var displaySubtitle: String? {
            let clean = (subtitle ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            if !clean.isEmpty { return clean }
            if let fallback = mode.publicSubtitle, fallback != displayTitle { return fallback }
            if needsAttention { return LiveSurfaceMode.needsLook.publicSubtitle }
            return nil
        }

        var resolvedDeepLink: URL {
            if let raw = deepLink?.trimmingCharacters(in: .whitespacesAndNewlines),
               !raw.isEmpty,
               let url = URL(string: raw) {
                return url
            }
            switch mode {
            case .workshop: return URL(string: "hakoniwa://t3")!
            case .generating: return URL(string: "hakoniwa://atelier")!
            case .working: return URL(string: "hakoniwa://chat")!
            case .listening: return URL(string: "shuxi://listen")!
            default: return URL(string: "hakoniwa://desk")!
            }
        }

        var isFocusCountdown: Bool {
            switch mode {
            case .focus, .depart, .windDown:
                return true
            default:
                return false
            }
        }
    }

    var sessionID: String
}
#endif
