import AppIntents
import SwiftUI
import WidgetKit
#if HIBI_UNIT_TESTS
@testable import Hibi
#endif
#if canImport(ActivityKit)
import ActivityKit

/// 锁屏与灵动岛上的箱庭（2026-12-01 升级，ref）：
/// - 视觉严格贴合箱庭暖黑光学语言（#121110 + 暖白 + 单一语义色：琥珀专注/运行、薄荷生图进度、珊瑚待拍板）；
/// - 录音/采集字眼继续严格隐蔽（ref），无事自动收岛（ref）；
/// - 专注/出门支持岛上原生「+10 分钟」「完成」按钮，工坊/生图/虹夏思考支持实时状态、进度与一键直达。
struct HakoniwaLiveActivityWidget: Widget {
    private static let warmBlack = Color(red: 0x12 / 255.0, green: 0x11 / 255.0, blue: 0x10 / 255.0)
    private static let inkPrimary = Color(red: 1.0, green: 0.992, blue: 0.973)
    private static let inkMuted = Color(red: 1.0, green: 0.972, blue: 0.922).opacity(0.72)
    private static let amber = Color(red: 0.93, green: 0.66, blue: 0.30)
    private static let mint = Color(red: 0.36, green: 0.84, blue: 0.64)
    private static let coral = Color(red: 1.0, green: 0.62, blue: 0.56)

    var body: some WidgetConfiguration {
        ActivityConfiguration(for: HakoniwaCaptureAttributes.self) { context in
            lockScreenView(state: context.state)
                .activityBackgroundTint(Self.warmBlack)
                .activitySystemActionForegroundColor(Self.inkPrimary)
        } dynamicIsland: { context in
            DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    HStack(spacing: 7) {
                        statusMark(context.state, size: 13)
                        Text(context.state.displayTitle)
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(Self.inkPrimary)
                            .lineLimit(1)
                    }
                    .padding(.leading, 4)
                }
                DynamicIslandExpandedRegion(.trailing) {
                    trailingMetric(context.state, compact: false)
                        .padding(.trailing, 4)
                }
                DynamicIslandExpandedRegion(.bottom) {
                    VStack(alignment: .leading, spacing: 9) {
                        if let line = context.state.displaySubtitle {
                            Text(line)
                                .font(.system(size: 13))
                                .foregroundStyle(Self.inkMuted)
                                .lineLimit(1)
                        }
                        if let progress = context.state.progress {
                            progressTrack(progress, accent: accentColor(context.state))
                        }
                        actionRow(state: context.state)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 4)
                    .padding(.top, 2)
                }
            } compactLeading: {
                statusMark(context.state, size: 12)
                    .padding(.leading, 2)
            } compactTrailing: {
                trailingMetric(context.state, compact: true)
                    .padding(.trailing, 2)
            } minimal: {
                statusMark(context.state, size: 11)
            }
            .widgetURL(context.state.resolvedDeepLink)
        }
    }

    func lockScreenView(state: HakoniwaCaptureAttributes.ContentState) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 11) {
                statusMark(state, size: 15)
                VStack(alignment: .leading, spacing: 2) {
                    Text(state.displayTitle)
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(Self.inkPrimary)
                        .lineLimit(1)
                    if let line = state.displaySubtitle {
                        Text(line)
                            .font(.system(size: 13))
                            .foregroundStyle(Self.inkMuted)
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: 6)
                trailingMetric(state, compact: false)
            }
            if let progress = state.progress {
                progressTrack(progress, accent: accentColor(state))
            }
            if state.isFocusCountdown || state.mode == .workshop {
                actionRow(state: state)
            }
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 14)
        .widgetURL(state.resolvedDeepLink)
    }

    private func accentColor(_ state: HakoniwaCaptureAttributes.ContentState) -> Color {
        if state.needsAttention { return Self.coral }
        if state.mode == .generating { return Self.mint }
        return Self.amber
    }

    @ViewBuilder
    private func statusMark(_ state: HakoniwaCaptureAttributes.ContentState, size: CGFloat) -> some View {
        switch state.mode {
        case .workshop:
            Image(systemName: state.needsAttention ? "exclamationmark.circle.fill" : "chevron.left.forwardslash.chevron.right")
                .font(.system(size: size, weight: .semibold))
                .foregroundStyle(state.needsAttention ? Self.coral : Self.amber)
                .accessibilityLabel(state.needsAttention ? "工坊待拍板" : "工坊运行中")
        case .generating:
            Image(systemName: "sparkles")
                .font(.system(size: size, weight: .semibold))
                .foregroundStyle(Self.mint)
                .accessibilityLabel("生图进行中")
        case .listening:
            Image(systemName: state.isRunning ? "headphones" : "pause.fill")
                .font(.system(size: size, weight: .semibold))
                .foregroundStyle(state.isRunning ? Self.amber : Self.inkMuted)
                .accessibilityLabel(state.isRunning ? "正在听书" : "听书已暂停")
        default:
            Group {
                if state.needsAttention {
                    Circle().strokeBorder(Self.coral, lineWidth: max(2, size * 0.18))
                } else if state.isRunning {
                    Circle().fill(Self.amber)
                } else {
                    Circle().strokeBorder(Self.amber.opacity(0.8), lineWidth: max(2, size * 0.18))
                }
            }
            .frame(width: size, height: size)
            .accessibilityLabel(state.needsAttention ? "要你看一眼" : (state.isRunning ? "进行中" : "已就绪"))
        }
    }

    @ViewBuilder
    private func trailingMetric(_ state: HakoniwaCaptureAttributes.ContentState, compact: Bool) -> some View {
        if let target = state.targetDate, target > Date() {
            Text(timerInterval: Date()...target, countsDown: true)
                .font(.system(size: compact ? 12 : 15, weight: .semibold, design: .rounded).monospacedDigit())
                .foregroundStyle(Self.amber)
                .frame(maxWidth: compact ? 52 : nil, alignment: .trailing)
        } else if let progress = state.progress {
            let pct = Int((max(0, min(1, progress)) * 100).rounded())
            Text("\(pct)%")
                .font(.system(size: compact ? 12 : 14, weight: .semibold, design: .rounded).monospacedDigit())
                .foregroundStyle(accentColor(state))
        } else if state.needsAttention {
            Text(compact ? "待定" : "等你拍板")
                .font(.system(size: compact ? 11 : 13, weight: .semibold))
                .foregroundStyle(Self.coral)
        } else if state.mode == .workshop, let cnt = state.badgeCount, cnt > 0 {
            Text(compact ? "\(cnt)" : "\(cnt) 条在跑")
                .font(.system(size: compact ? 12 : 13, weight: .semibold, design: .rounded).monospacedDigit())
                .foregroundStyle(Self.amber)
        } else if state.mode == .working || state.mode == .workshop {
            Image(systemName: "ellipsis")
                .font(.system(size: 12, weight: .bold))
                .foregroundStyle(Self.inkMuted)
        }
    }

    private func progressTrack(_ value: Double, accent: Color) -> some View {
        let clamped = max(0.04, min(1.0, value))
        return GeometryReader { geo in
            ZStack(alignment: .leading) {
                Capsule()
                    .fill(Color.white.opacity(0.14))
                Capsule()
                    .fill(accent)
                    .frame(width: max(8, geo.size.width * clamped))
            }
        }
        .frame(height: 3.5)
    }

    @ViewBuilder
    private func actionRow(state: HakoniwaCaptureAttributes.ContentState) -> some View {
        HStack(spacing: 8) {
            if state.isFocusCountdown {
                let sid = state.activeSessionID ?? ""
                Button(intent: ExtendFocusLiveIntent(sessionID: sid, addMinutes: 10)) {
                    Label("+10 分钟", systemImage: "plus.circle")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(Self.inkPrimary)
                        .padding(.horizontal, 11)
                        .padding(.vertical, 6)
                        .background(Color.white.opacity(0.12), in: Capsule())
                }
                .buttonStyle(.plain)

                Button(intent: CompleteFocusLiveIntent(sessionID: sid)) {
                    Label("完成", systemImage: "checkmark")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(Self.warmBlack)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 6)
                        .background(Self.amber, in: Capsule())
                }
                .buttonStyle(.plain)
            } else {
                Link(destination: state.resolvedDeepLink) {
                    Text(state.needsAttention ? "去拍板" : (state.mode == .generating ? "看画桌" : (state.mode == .listening ? "去书箱听书" : "打开看看")))
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(state.needsAttention ? Self.warmBlack : Self.inkPrimary)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 6)
                        .background(state.needsAttention ? Self.coral : Color.white.opacity(0.14), in: Capsule())
                }
                Spacer(minLength: 4)
                Button(intent: DismissLiveActivityIntent()) {
                    Image(systemName: "xmark")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(Self.inkMuted)
                        .frame(width: 26, height: 26)
                        .background(Color.white.opacity(0.10), in: Circle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("收起灵动岛")
            }
        }
    }
}
#endif
