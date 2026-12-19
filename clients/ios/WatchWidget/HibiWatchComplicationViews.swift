import SwiftUI
import WidgetKit
#if HIBI_UNIT_TESTS
@testable import Hibi
#endif

/// 系统表盘上的箱庭小组件怎么画。和 app 里的表盘同一套记号，旁人看只是个图标：
/// 悬日实心 = 在运行，空心 = 没在运行，空心里多一颗点 = 要你看一眼。
/// 有的表盘会把小组件染成单色，所以状态靠形状分，不靠颜色。
struct HakoniwaComplicationState: Equatable {
    var running: Bool
    var attention: Bool
    var flagged: Bool
    var nextSchedule: String?

    init(_ snap: WatchWidgetSnapshot, at date: Date = Date()) {
        running = snap.isRecording
        attention = snap.needsAttention
        flagged = snap.flagged
        nextSchedule = snap.scheduleLine(at: date)
    }

    /// 小组件上除了图标以外的那一行字
    var line: String? {
        attention ? "点一下看看" : nextSchedule
    }

    var accessibilityLabel: String {
        let status = attention ? "要你看一眼" : (running ? "在运行" : "没在运行")
        return ["箱庭", status, nextSchedule].compactMap { $0 }.joined(separator: "，")
    }
}

private enum ComplicationPalette {
    static let amber = Color(red: 0.93, green: 0.67, blue: 0.32)
    static let coral = Color(red: 0.95, green: 0.42, blue: 0.38)
    static let bone = Color(red: 0.98, green: 0.968, blue: 0.945)
    static let boneShade = Color(red: 0.78, green: 0.75, blue: 0.70)
}

/// 只有一颗悬日（四角弧形槽位这种很小的地方用）
struct HakoniwaComplicationSun: View {
    var state: HakoniwaComplicationState
    @Environment(\.widgetRenderingMode) private var renderingMode

    var body: some View {
        GeometryReader { geo in
            let d = min(geo.size.width, geo.size.height)
            let tint = renderingMode == .fullColor
                ? (state.attention ? ComplicationPalette.coral : ComplicationPalette.amber)
                : Color.primary
            ZStack {
                if state.attention {
                    Circle().strokeBorder(tint, lineWidth: max(1.5, d * 0.14))
                    Circle().fill(tint).frame(width: d * 0.3, height: d * 0.3)
                } else if state.running {
                    Circle().fill(tint)
                } else {
                    Circle().strokeBorder(tint, lineWidth: max(1.5, d * 0.14))
                }
            }
            .frame(width: d, height: d)
            .position(x: geo.size.width / 2, y: geo.size.height / 2)
        }
        .widgetAccentable()
    }
}

/// 悬日压在庭石后面的小图标（圆形槽位、矩形槽位左侧用）
struct HakoniwaComplicationMark: View {
    var state: HakoniwaComplicationState
    @Environment(\.widgetRenderingMode) private var renderingMode

    var body: some View {
        GeometryReader { geo in
            let d = min(geo.size.width, geo.size.height)
            ZStack {
                HakoniwaComplicationSun(state: state)
                    .frame(width: d * 0.42, height: d * 0.42)
                    .position(x: d * 0.63, y: d * 0.34)

                HakoniwaStone()
                    .fill(stoneFill)
                    .frame(width: d * 0.68, height: d * 0.40)
                    .position(x: d * 0.43, y: d * 0.67)

                if state.flagged && state.running && !state.attention {
                    HakoniwaFourPointStar()
                        .fill(renderingMode == .fullColor ? ComplicationPalette.amber : Color.primary)
                        .frame(width: d * 0.17, height: d * 0.17)
                        .position(x: d * 0.90, y: d * 0.13)
                        .widgetAccentable()
                }
            }
            .frame(width: d, height: d)
            .position(x: geo.size.width / 2, y: geo.size.height / 2)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(state.accessibilityLabel)
    }

    private var stoneFill: AnyShapeStyle {
        renderingMode == .fullColor
            ? AnyShapeStyle(LinearGradient(
                colors: [ComplicationPalette.bone, ComplicationPalette.boneShade],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            ))
            : AnyShapeStyle(Color.primary.opacity(0.92))
    }
}

/// 矩形槽位和智能叠放：图标、「箱庭」、下一个日程
struct HakoniwaRectangularComplication: View {
    var state: HakoniwaComplicationState

    var body: some View {
        HStack(spacing: 9) {
            HakoniwaComplicationMark(state: state)
                .frame(width: 38, height: 38)
            VStack(alignment: .leading, spacing: 1) {
                Text("箱庭")
                    .font(.headline)
                    .foregroundStyle(.primary)
                if let line = state.line {
                    Text(line)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
            }
            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(state.accessibilityLabel)
    }
}
