import SwiftUI
#if HIBI_UNIT_TESTS
@testable import Hibi
#endif

enum WatchFacePalette {
    // OLED 纯黑：和表圈融在一起，不露出屏幕边界
    static let pureBlack = Color.black
    static let surfaceMuted = Color(white: 0.14)
    // 骨白与钛沙：呼应图标里的庭石和 Ultra 2 的钛壳
    static let bone = Color(red: 0.98, green: 0.968, blue: 0.945)
    static let sand = Color(red: 0.80, green: 0.74, blue: 0.65)
    static let inkSecondary = Color(red: 0.94, green: 0.91, blue: 0.86).opacity(0.78)
    static let inkMuted = Color(red: 0.94, green: 0.91, blue: 0.86).opacity(0.62)
    static let amberLight = Color(red: 1.0, green: 0.84, blue: 0.50)
    static let amber = Color(red: 0.93, green: 0.67, blue: 0.32)
    static let amberDeep = Color(red: 0.82, green: 0.50, blue: 0.16)
    static let amberInk = Color(red: 0x20 / 255.0, green: 0x12 / 255.0, blue: 0x05 / 255.0)
    static let errorCoral = Color(red: 0.95, green: 0.42, blue: 0.38)
}

/// 表盘一帧要画的全部内容（极境模块 / 悬日精修 / 日轨禅石 三套表盘共用同一状态快照）。
struct WatchFaceState {
    var now: Date
    var isRecording: Bool
    var flagged: Bool
    var needsAttention: Bool
    var dimmed: Bool
    var schedule: String?
    var battery: Int?
    /// 悬日里那颗实心的大小：在运行是 1，没在运行是 0；长按时朝另一头走
    var sunFill: CGFloat
    /// 抬腕正在听你对着手表说话时，悬日外圈微亮（隐蔽且一眼可知）
    var listeningPulse: Bool = false
    /// 日常常驻表盘附加信息（天气、实时心率、今日步数、优先级动态主槽）
    var weather: WatchWeatherSnapshot? = nil
    var heartRate: Int? = nil
    var stepsToday: Int? = nil
    var contextCard: WatchFaceContextCard? = nil

    private static let weekdays = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"]

    private var parts: DateComponents {
        Calendar.current.dateComponents([.hour, .minute, .second, .month, .day, .weekday], from: now)
    }

    var hour: Int { parts.hour ?? 0 }
    var minute: Int { parts.minute ?? 0 }
    var hourText: String { String(format: "%02d", hour) }
    var minuteText: String { String(format: "%02d", minute) }
    var timeText: String { "\(hourText):\(minuteText)" }
    var secondText: String { String(format: "%02d", parts.second ?? 0) }
    var dateText: String { "\(parts.month ?? 1)月\(parts.day ?? 1)日" }
    var shortDateText: String { "\(parts.month ?? 1)/\(parts.day ?? 1) \(weekdayText)" }
    var weekdayText: String { Self.weekdays[max(1, min(7, parts.weekday ?? 1)) - 1] }
    var stepsText: String? { WatchFaceContextResolver.formatSteps(stepsToday) }

    private var dayHours: Double { Double(hour) + Double(minute) / 60 }

    /// 6 点到 18 点是白天
    var isDaytime: Bool { dayHours >= 6 && dayHours < 18 }

    /// 日（夜里是月）从东到西走了多远，0...1
    var skyProgress: Double {
        isDaytime ? (dayHours - 6) / 12 : ((dayHours + 6).truncatingRemainder(dividingBy: 24)) / 12
    }

    var accessibilityTime: String { "\(hour) 点 \(minute) 分，\(dateText)\(weekdayText)" }
}

/// 箱庭图标里的悬日。实心 = 正在运行，空心环 = 待机，珊瑚环 = 需要看一眼；旁人看只是一颗装饰。
/// `fill` 是里面那颗实心的大小（0 空、1 满）：长按表盘时它慢慢充满或放空，到头才算数。
struct HakoniwaSun: View {
    var diameter: CGFloat
    var fill: CGFloat
    var attention: Bool = false
    var dimmed: Bool = false
    /// 夜里换成骨白的月
    var moon: Bool = false

    var body: some View {
        let ring = max(2, diameter * 0.12)
        let tint = moon ? WatchFacePalette.sand : WatchFacePalette.amber
        ZStack {
            Circle()
                .strokeBorder(
                    attention ? WatchFacePalette.errorCoral.opacity(dimmed ? 0.6 : 1) : tint.opacity(dimmed ? 0.42 : 0.78),
                    lineWidth: ring
                )
            Circle()
                .fill(
                    RadialGradient(
                        colors: moon
                            ? [WatchFacePalette.bone, WatchFacePalette.sand]
                            : [WatchFacePalette.amberLight, WatchFacePalette.amber, WatchFacePalette.amberDeep],
                        center: UnitPoint(x: 0.36, y: 0.30),
                        startRadius: 0,
                        endRadius: diameter * 0.78
                    )
                )
                .shadow(
                    color: (moon ? WatchFacePalette.bone : WatchFacePalette.amber).opacity(dimmed ? 0 : 0.42 * fill),
                    radius: diameter * 0.28
                )
                .scaleEffect(fill)
                .opacity(dimmed ? 0.62 : 1)
        }
        .frame(width: diameter, height: diameter)
    }
}

/// 电量：小圆环加数字，20% 以下转琥珀。
struct PowerReserveGauge: View {
    let percent: Int
    var dimmed: Bool = false

    var body: some View {
        let ratio = CGFloat(min(100, max(0, percent))) / 100.0
        let tint = percent <= 20 ? WatchFacePalette.amber : WatchFacePalette.inkSecondary
        HStack(spacing: 5) {
            ZStack {
                Circle()
                    .stroke(Color.white.opacity(0.18), lineWidth: 2)
                Circle()
                    .trim(from: 0, to: ratio)
                    .stroke(tint, style: StrokeStyle(lineWidth: 2, lineCap: .round))
                    .rotationEffect(.degrees(-90))
            }
            .frame(width: 12, height: 12)

            Text("\(percent)")
                .font(.system(size: 13, weight: .semibold, design: .rounded).monospacedDigit())
                .foregroundStyle(tint)
        }
        .opacity(dimmed ? 0.7 : 1)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("电量 \(percent)%")
    }
}

/// 5 格胶囊电平条（仅在第 2 页展示）。
struct WatchMicLevelBars: View {
    let level: Float
    var body: some View {
        let scales = WatchAudioMetering.barScales(for: level)
        HStack(alignment: .center, spacing: 2.5) {
            ForEach(0..<scales.count, id: \.self) { idx in
                Capsule()
                    .fill(WatchFacePalette.amber.opacity(level > 0.03 ? 0.92 : 0.35))
                    .frame(width: 3, height: max(3.5, 14.0 * scales[idx]))
            }
        }
        .frame(height: 15)
        .animation(.linear(duration: 0.15), value: level)
        .accessibilityHidden(true)
    }
}
