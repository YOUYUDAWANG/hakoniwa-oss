import SwiftUI
#if HIBI_UNIT_TESTS
@testable import Hibi
#endif

/// Apple Watch Ultra 2 (49mm, 205×251pt) 四角圆角安全留白标尺：左右 ≥18pt，上下 ≥22pt。
enum WatchUltra2Metrics {
    static let designWidth: CGFloat = 205
    static let designHeight: CGFloat = 251
    static let horizontalInset: CGFloat = 19
    static let verticalInset: CGFloat = 23
}

/// 三版表盘共用：把 205pt 宽的设计稿按屏宽等比放大，完美贴合 Apple Watch Ultra 2 (49mm)。
private struct FaceCanvas<Content: View>: View {
    @ViewBuilder var content: (_ unit: CGFloat, _ size: CGSize) -> Content

    var body: some View {
        GeometryReader { geo in
            content(geo.size.width / WatchUltra2Metrics.designWidth, geo.size)
        }
    }
}

private extension WatchFaceState {
    var boneInk: Color { WatchFacePalette.bone.opacity(dimmed ? 0.68 : 1) }
    var sandInk: Color { WatchFacePalette.sand.opacity(dimmed ? 0.64 : 1) }
    var noteInk: Color { WatchFacePalette.inkSecondary.opacity(dimmed ? 0.68 : 1) }
    var mutedInk: Color { WatchFacePalette.inkMuted.opacity(dimmed ? 0.55 : 1) }
}

/// 悬日旁的重点暗记
private struct FlagSpark: View {
    var size: CGFloat
    var dimmed: Bool
    var body: some View {
        HakoniwaFourPointStar()
            .fill(WatchFacePalette.amber.opacity(dimmed ? 0.55 : 1))
            .frame(width: size, height: size)
    }
}

/// 悬日状态指示（带抬腕收音微亮外环 + 书签星点，纯几何零录音字样）
private struct SunStatusBadge: View {
    let state: WatchFaceState
    var diameter: CGFloat
    var unit: CGFloat

    var body: some View {
        HStack(spacing: 4.5 * unit) {
            ZStack {
                if state.listeningPulse {
                    Circle()
                        .stroke(WatchFacePalette.amberLight.opacity(state.dimmed ? 0.45 : 0.85), lineWidth: 1.8 * unit)
                        .frame(width: diameter + 6.5 * unit, height: diameter + 6.5 * unit)
                }
                HakoniwaSun(
                    diameter: diameter,
                    fill: state.sunFill,
                    attention: state.needsAttention,
                    dimmed: state.dimmed
                )
            }
            if state.flagged && state.isRecording {
                FlagSpark(size: 8.5 * unit, dimmed: state.dimmed)
            }
        }
        .frame(height: diameter + 3 * unit)
    }
}

private struct WeatherTag: View {
    let weather: WatchWeatherSnapshot
    let state: WatchFaceState
    let unit: CGFloat

    var body: some View {
        HStack(spacing: 3 * unit) {
            Image(systemName: weather.symbol)
                .font(.system(size: 11 * unit, weight: .semibold))
                .foregroundStyle(WatchFacePalette.amberLight.opacity(state.dimmed ? 0.6 : 0.96))
            Text("\(weather.tempC)°")
                .font(.system(size: 12.5 * unit, weight: .semibold, design: .rounded).monospacedDigit())
                .foregroundStyle(state.boneInk)
        }
    }
}

private struct HeartRateTag: View {
    let bpm: Int
    let state: WatchFaceState
    let unit: CGFloat

    var body: some View {
        HStack(spacing: 3 * unit) {
            Image(systemName: "heart.fill")
                .font(.system(size: 9.5 * unit))
                .foregroundStyle(WatchFacePalette.errorCoral.opacity(state.dimmed ? 0.48 : 0.9))
            Text("\(bpm)")
                .font(.system(size: 12 * unit, weight: .semibold, design: .rounded).monospacedDigit())
                .foregroundStyle(state.sandInk)
        }
    }
}

private struct ThinFocusProgressBar: View {
    let progress: Double
    let dimmed: Bool
    let unit: CGFloat

    var body: some View {
        GeometryReader { geo in
            let w = geo.size.width * CGFloat(min(1, max(0, progress)))
            ZStack(alignment: .leading) {
                Capsule().fill(Color.white.opacity(dimmed ? 0.08 : 0.14))
                Capsule()
                    .fill(
                        LinearGradient(
                            colors: [WatchFacePalette.amber, WatchFacePalette.amberLight],
                            startPoint: .leading,
                            endPoint: .trailing
                        )
                    )
                    .opacity(dimmed ? 0.55 : 1)
                    .frame(width: max(3 * unit, w))
            }
        }
        .frame(height: 2.8 * unit)
    }
}

/// 从 12 点钟正中顺时针绕屏一圈的圆角矩形路径（供 Ultra 2 外缘专注进度细环使用）。
private struct UltraPerimeterTrack: Shape {
    var cornerRadius: CGFloat

    func path(in rect: CGRect) -> Path {
        let r = min(cornerRadius, min(rect.width, rect.height) / 2)
        var p = Path()
        p.move(to: CGPoint(x: rect.midX, y: rect.minY))
        p.addLine(to: CGPoint(x: rect.maxX - r, y: rect.minY))
        p.addArc(center: CGPoint(x: rect.maxX - r, y: rect.minY + r), radius: r, startAngle: .degrees(-90), endAngle: .degrees(0), clockwise: false)
        p.addLine(to: CGPoint(x: rect.maxX, y: rect.maxY - r))
        p.addArc(center: CGPoint(x: rect.maxX - r, y: rect.maxY - r), radius: r, startAngle: .degrees(0), endAngle: .degrees(90), clockwise: false)
        p.addLine(to: CGPoint(x: rect.minX + r, y: rect.maxY))
        p.addArc(center: CGPoint(x: rect.minX + r, y: rect.maxY - r), radius: r, startAngle: .degrees(90), endAngle: .degrees(180), clockwise: false)
        p.addLine(to: CGPoint(x: rect.minX, y: rect.minY + r))
        p.addArc(center: CGPoint(x: rect.minX + r, y: rect.minY + r), radius: r, startAngle: .degrees(180), endAngle: .degrees(270), clockwise: false)
        p.closeSubpath()
        return p
    }
}

extension WatchFaceStyle {
    @ViewBuilder
    func face(_ state: WatchFaceState, tap: @escaping () -> Void = {}) -> some View {
        switch self {
        case .modular: WatchFaceModularUltra(state: state, onTapContext: tap)
        case .sunNumerals: WatchFaceSunNumerals(state: state, onTapContext: tap)
        case .solarHorizon: WatchFaceSolarHorizon(state: state, onTapContext: tap)
        case .seaside: IllustratedDial(style: self, state: state, artwork: "Seaside", tap: tap)
        case .fold: IllustratedDial(style: self, state: state, artwork: nil, tap: tap)
        case .vinyl: IllustratedDial(style: self, state: state, artwork: "Vinyl", tap: tap)
        case .luna: IllustratedDial(style: self, state: state, artwork: "Luna", tap: tap)
        case .fuji: IllustratedDial(style: self, state: state, artwork: "Fuji", tap: tap)
        }
    }
}

private struct IllustratedDial: View {
    let style: WatchFaceStyle
    let state: WatchFaceState
    let artwork: String?
    let tap: () -> Void
    private let paper = Color(red: 0.99, green: 0.95, blue: 0.84)
    private let blueInk = Color(red: 0.08, green: 0.16, blue: 0.22)
    private static let months = ["睦月","如月","弥生","卯月","皐月","水無月","文月","葉月","長月","神無月","霜月","師走"]

    private var instant: WatchFaceContextCard? {
        guard !state.dimmed, let card = state.contextCard else { return nil }
        if card.destination == .agenda && card.accent != .amber { return nil }
        return card
    }

    var body: some View {
        GeometryReader { geo in
            let factor = min(geo.size.width / 205, geo.size.height / 251)
            ZStack {
                Color.black
                if let artwork {
                    Image(artwork).resizable().frame(width: 205, height: 251)
                        .opacity(state.dimmed ? 0.17 : 1)
                }
                content.opacity(state.dimmed ? 0.72 : 1)
                if let card = instant {
                    Button(action: tap) {
                        Text([card.leading, card.title].compactMap { $0 }.joined(separator: "  "))
                            .font(.system(size: 12, weight: .semibold))
                            .lineLimit(1).foregroundStyle(.white)
                            .padding(.horizontal, 10).padding(.vertical, 5)
                            .background(.black.opacity(0.83), in: Capsule())
                            .frame(width: 173, height: 44).contentShape(Rectangle())
                    }
                    .buttonStyle(.plain).position(x: 102.5, y: style == .fold ? 126 : style == .luna ? 148 : 121)
                }
                if state.needsAttention || state.isRecording || state.sunFill > 0 || state.listeningPulse {
                    HakoniwaSun(diameter: 10, fill: state.sunFill, attention: state.needsAttention, dimmed: state.dimmed)
                        .padding(3).background(.black.opacity(0.75), in: Circle())
                        .position(x: 24, y: style == .fold ? 126 : 29)
                }
            }
            .frame(width: 205, height: 251)
            .scaleEffect(factor)
            .position(x: geo.size.width / 2, y: geo.size.height / 2)
        }
        .background(.black)
    }

    @ViewBuilder private var content: some View {
        let date = Calendar(identifier: .gregorian).dateComponents([.month, .day, .weekday], from: state.now)
        let month = date.month ?? 1
        let day = date.day ?? 1
        let weekday = (date.weekday ?? 1) - 1
        switch style {
        case .seaside:
            if !state.dimmed {
                Text("\(state.dateText)　\(state.weekdayText)")
                    .font(.system(size: 11, weight: .semibold)).foregroundStyle(.white).position(x: 102, y: 34)
            }
            clock(56, .semibold, .white).position(x: 102, y: 66)
        case .fold:
            if !state.dimmed {
                VStack(spacing: 0) {
                    Color(red: 0.18, green: 0.20, blue: 0.19)
                    Color(red: 0.14, green: 0.14, blue: 0.16)
                }
            }
            foldNumber(state.hourText, Color(red: 0.82, green: 0.97, blue: 0.56), 65)
            foldNumber(state.minuteText, Color(red: 0.76, green: 0.69, blue: 0.99), 187)
            if !state.dimmed && instant == nil {
                let week = ["SUN","MON","TUE","WED","THU","FRI","SAT"][weekday]
                Text(verbatim: String(format: "%@  %02d . %02d", week, month, day))
                    .font(.system(size: 10, weight: .bold)).tracking(0.7)
                    .foregroundStyle(.white).padding(.horizontal, 10).padding(.vertical, 4)
                    .background(.black, in: Capsule())
            }
        case .vinyl:
            clock(38, .semibold, paper).position(x: 69, y: 216)
            if !state.dimmed {
                HStack(spacing: 2.5) {
                    ForEach([6,12,22,16,10,18,8,13,7], id: \.self) { h in
                        Capsule().frame(width: 2.5, height: CGFloat(h))
                    }
                }.foregroundStyle(Color(red: 1, green: 0.51, blue: 0.36)).position(x: 157, y: 218)
            }
        case .luna:
            clock(49, .light, Color(red: 0.92, green: 0.95, blue: 1)).position(x: 102, y: 188)
            if !state.dimmed {
                Text("\(state.dateText)　\(state.weekdayText)").foregroundStyle(Color(red: 0.62, green: 0.72, blue: 0.86))
                    .font(.system(size: 11)).position(x: 102, y: 225)
            }
        case .fuji:
            Text(state.timeText).font(.system(size: 48, weight: .regular, design: .serif))
                .tracking(-1.6).foregroundStyle(state.dimmed ? paper : blueInk)
                .lineLimit(1).minimumScaleFactor(0.8).frame(width: 142).position(x: 83, y: 63)
            if !state.dimmed {
                VStack(spacing: 4) {
                    Text(Self.months[month-1].map(String.init).joined(separator: "\n")).foregroundStyle(blueInk)
                    Text(["日","月","火","水","木","金","土"][weekday]).foregroundStyle(paper)
                        .frame(width: 16, height: 17).background(Color(red: 0.72, green: 0.27, blue: 0.19))
                }.font(.system(size: 11, weight: .medium, design: .serif)).position(x: 173, y: 55)
            }
        default: EmptyView()
        }
    }

    private func clock(_ size: CGFloat, _ weight: Font.Weight, _ ink: Color) -> some View {
        Text(state.timeText).font(.system(size: size, weight: weight)).monospacedDigit()
            .tracking(-size * 0.04).foregroundStyle(ink)
    }

    private func foldNumber(_ value: String, _ ink: Color, _ y: CGFloat) -> some View {
        Text(value).font(.system(size: 132, weight: .black)).monospacedDigit()
            .fixedSize().foregroundStyle(ink).position(x: 102.5, y: y)
    }
}

// MARK: - 方案 A：极境模块（Modular Ultra 极简黑金版）

struct WatchFaceModularUltra: View {
    let state: WatchFaceState
    var onTapContext: () -> Void = {}

    var body: some View {
        FaceCanvas { u, _ in
            ZStack {
                // Ultra 2 外缘细环：平时极克制；进行专注/出门倒计时时沿 12 点钟方向走琥珀进度
                if let prog = state.contextCard?.progress, prog > 0 {
                    UltraPerimeterTrack(cornerRadius: 38 * u)
                        .trim(from: 0, to: CGFloat(prog))
                        .stroke(
                            WatchFacePalette.amber.opacity(state.dimmed ? 0.34 : 0.78),
                            style: StrokeStyle(lineWidth: 2 * u, lineCap: .round)
                        )
                        .padding(4 * u)
                }

                VStack(spacing: 0) {
                    // 1. 顶栏：悬日 + 11/27 周五 | 右侧天气
                    HStack(alignment: .center, spacing: 0) {
                        HStack(spacing: 6 * u) {
                            SunStatusBadge(state: state, diameter: 15 * u, unit: u)
                            Text(state.shortDateText)
                                .font(.system(size: 12.5 * u, weight: .semibold, design: .rounded))
                                .foregroundStyle(state.sandInk)
                                .lineLimit(1)
                        }
                        Spacer(minLength: 4 * u)
                        if let w = state.weather {
                            WeatherTag(weather: w, state: state, unit: u)
                        }
                    }

                    Spacer(minLength: 4 * u)

                    // 2. 横向主时间 + 右上角秒数（瑞士网格左右严格对齐）
                    HStack(alignment: .top, spacing: 0) {
                        Text(state.timeText)
                            .font(.system(size: 54 * u, weight: .bold, design: .rounded).monospacedDigit())
                            .tracking(-2.2 * u)
                            .foregroundStyle(state.boneInk)
                            .lineLimit(1)
                            .minimumScaleFactor(0.85)
                        Spacer(minLength: 2 * u)
                        if !state.dimmed {
                            Text(state.secondText)
                                .font(.system(size: 15 * u, weight: .semibold, design: .rounded).monospacedDigit())
                                .foregroundStyle(state.mutedInk)
                                .padding(.top, 8 * u)
                        }
                    }

                    Spacer(minLength: 6 * u)

                    // 3. 中下全宽动态主槽（只显示此刻最该看的那 1 件事，可轻点直达第 2 页）
                    if let card = state.contextCard {
                        Button(action: onTapContext) {
                            VStack(alignment: .leading, spacing: 0) {
                                HStack(alignment: .center, spacing: 8 * u) {
                                    RoundedRectangle(cornerRadius: 1.5 * u)
                                        .fill(accentColor(for: card.accent))
                                        .frame(width: 2 * u, height: !state.dimmed && (card.subtitle != nil || card.progress != nil) ? 30 * u : 16 * u)

                                    VStack(alignment: .leading, spacing: 3.5 * u) {
                                        HStack(spacing: 5 * u) {
                                            if let leading = card.leading {
                                                Text(leading)
                                                    .font(.system(size: 13.5 * u, weight: .bold, design: .rounded).monospacedDigit())
                                                    .foregroundStyle(card.accent == .amber ? WatchFacePalette.amberLight.opacity(state.dimmed ? 0.7 : 1) : state.boneInk)
                                            }
                                            Text(card.title)
                                                .font(.system(size: 13.5 * u, weight: .semibold, design: .rounded))
                                                .foregroundStyle(state.boneInk)
                                                .minimumScaleFactor(0.9)
                                                .lineLimit(1)
                                        }
                                        if let prog = card.progress {
                                            ThinFocusProgressBar(progress: prog, dimmed: state.dimmed, unit: u)
                                        } else if let sub = card.subtitle, !state.dimmed {
                                            Text(sub)
                                                .font(.system(size: 11.5 * u, weight: .medium, design: .rounded))
                                                .foregroundStyle(state.sandInk)
                                                .lineLimit(1)
                                        }
                                    }
                                    Spacer(minLength: 0)
                                }
                            }
                            .frame(minHeight: 44 * u)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }

                    Spacer(minLength: 6 * u)

                    // 4. 底栏三指标：心率 · 今日步数 · 电量环
                    HStack(alignment: .center, spacing: 0) {
                        if let hr = state.heartRate, hr > 0 {
                            HeartRateTag(bpm: hr, state: state, unit: u)
                        } else if let steps = state.stepsText {
                            Text(steps)
                                .font(.system(size: 11.5 * u, weight: .semibold, design: .rounded).monospacedDigit())
                                .foregroundStyle(state.sandInk)
                        }
                        Spacer(minLength: 4 * u)
                        if state.heartRate != nil && (state.heartRate ?? 0) > 0, let steps = state.stepsText {
                            Text(steps)
                                .font(.system(size: 11.5 * u, weight: .semibold, design: .rounded).monospacedDigit())
                                .foregroundStyle(state.sandInk)
                            Spacer(minLength: 4 * u)
                        }
                        if let battery = state.battery {
                            PowerReserveGauge(percent: battery, dimmed: state.dimmed)
                        }
                    }
                }
                .padding(.horizontal, WatchUltra2Metrics.horizontalInset * u)
                .padding(.vertical, WatchUltra2Metrics.verticalInset * u)
            }
        }
    }

    private func accentColor(for accent: WatchFaceContextAccent) -> Color {
        switch accent {
        case .amber: return WatchFacePalette.amber.opacity(state.dimmed ? 0.55 : 1)
        case .bone: return state.sandInk
        case .sand: return WatchFacePalette.sand.opacity(state.dimmed ? 0.45 : 0.8)
        }
    }
}

// MARK: - 方案 B：悬日精修（保留两行大数字，顶底横栏彻底解堵）

struct WatchFaceSunNumerals: View {
    let state: WatchFaceState
    var onTapContext: () -> Void = {}

    var body: some View {
        FaceCanvas { u, _ in
            VStack(spacing: 0) {
                // 1. 全宽顶栏：悬日 + 日期星期 | 右侧天气
                HStack(alignment: .center, spacing: 0) {
                    HStack(spacing: 5.5 * u) {
                        SunStatusBadge(state: state, diameter: 15 * u, unit: u)
                        Text("\(state.dateText) \(state.weekdayText)")
                            .font(.system(size: 12 * u, weight: .semibold, design: .rounded))
                            .foregroundStyle(state.sandInk)
                            .lineLimit(1)
                    }
                    Spacer(minLength: 4 * u)
                    if let w = state.weather {
                        WeatherTag(weather: w, state: state, unit: u)
                    }
                }

                Spacer(minLength: 2 * u)

                // 2. 中间双栏：左栏只留当下最要紧的一件事，右栏两行大数字
                HStack(alignment: .center, spacing: 4 * u) {
                    VStack(alignment: .leading, spacing: 6 * u) {
                        if let card = state.contextCard {
                            Button(action: onTapContext) {
                                VStack(alignment: .leading, spacing: 3 * u) {
                                    if let leading = card.leading {
                                        Text(leading)
                                            .font(.system(size: 13 * u, weight: .bold, design: .rounded).monospacedDigit())
                                            .foregroundStyle(card.accent == .amber ? WatchFacePalette.amberLight.opacity(state.dimmed ? 0.7 : 1) : state.boneInk)
                                            .lineLimit(1)
                                    }
                                    Text(card.title)
                                        .font(.system(size: 12.5 * u, weight: .medium, design: .rounded))
                                        .foregroundStyle(state.boneInk)
                                        .lineLimit(2)
                                        .multilineTextAlignment(.leading)
                                    if let prog = card.progress {
                                        ThinFocusProgressBar(progress: prog, dimmed: state.dimmed, unit: u)
                                            .frame(width: 68 * u)
                                            .padding(.top, 2 * u)
                                    } else if let sub = card.subtitle, !state.dimmed {
                                        Text(sub)
                                            .font(.system(size: 11 * u, weight: .semibold, design: .rounded))
                                            .foregroundStyle(state.sandInk)
                                            .lineLimit(2)
                                            .padding(.top, 2 * u)
                                    }
                                }
                                .frame(maxWidth: .infinity, minHeight: 44 * u, alignment: .leading)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .frame(width: 76 * u, alignment: .leading)

                    Spacer(minLength: 0)

                    VStack(alignment: .trailing, spacing: -19 * u) {
                        numeral(state.hourText, color: state.boneInk, unit: u)
                        numeral(state.minuteText, color: state.sandInk, unit: u)
                    }
                }

                Spacer(minLength: 2 * u)

                // 3. 全宽底栏：心率 | 居中秒数 | 电量环
                ZStack {
                    HStack(alignment: .center) {
                        if let hr = state.heartRate, hr > 0 {
                            HeartRateTag(bpm: hr, state: state, unit: u)
                        } else if let steps = state.stepsText {
                            Text(steps)
                                .font(.system(size: 11.5 * u, weight: .semibold, design: .rounded).monospacedDigit())
                                .foregroundStyle(state.sandInk)
                        }
                        Spacer()
                        if let battery = state.battery {
                            PowerReserveGauge(percent: battery, dimmed: state.dimmed)
                        }
                    }
                    if !state.dimmed {
                        Text(":\(state.secondText)")
                            .font(.system(size: 13 * u, weight: .medium, design: .rounded).monospacedDigit())
                            .foregroundStyle(state.mutedInk)
                    }
                }
            }
            .padding(.horizontal, WatchUltra2Metrics.horizontalInset * u)
            .padding(.vertical, WatchUltra2Metrics.verticalInset * u)
        }
    }

    private func numeral(_ text: String, color: Color, unit u: CGFloat) -> some View {
        Text(text)
            .font(.system(size: 72 * u, weight: .bold, design: .rounded).monospacedDigit())
            .tracking(-2.4 * u)
            .foregroundStyle(color)
            .fixedSize()
    }
}

// MARK: - 方案 C：日轨禅石（太阳/月相沿弧线实时滑行，极简高留白）

private struct SolarHorizonArc: Shape {
    func path(in rect: CGRect) -> Path {
        var p = Path()
        let start = CGPoint(x: rect.minX + 6, y: rect.maxY - 6)
        let end = CGPoint(x: rect.maxX - 6, y: rect.maxY - 6)
        let ctrl = CGPoint(x: rect.midX, y: rect.minY - 4)
        p.move(to: start)
        p.addQuadCurve(to: end, control: ctrl)
        return p
    }

    static func point(in size: CGSize, t rawT: Double) -> CGPoint {
        let t = CGFloat(min(1, max(0, rawT)))
        let p0 = CGPoint(x: 6, y: size.height - 6)
        let p1 = CGPoint(x: size.width / 2, y: -4)
        let p2 = CGPoint(x: size.width - 6, y: size.height - 6)
        let u = 1 - t
        let x = u * u * p0.x + 2 * u * t * p1.x + t * t * p2.x
        let y = u * u * p0.y + 2 * u * t * p1.y + t * t * p2.y
        return CGPoint(x: x, y: y)
    }
}

struct WatchFaceSolarHorizon: View {
    let state: WatchFaceState
    var onTapContext: () -> Void = {}

    var body: some View {
        FaceCanvas { u, _ in
            VStack(spacing: 0) {
                // 1. 顶部天球弧轨：悬日（夜里为月）随真实时间滑行，实心/空心隐蔽表达 24h 运行态
                GeometryReader { geo in
                    let t = min(0.95, max(0.05, state.skyProgress))
                    let pt = SolarHorizonArc.point(in: geo.size, t: t)
                    let arcTint = state.isDaytime ? WatchFacePalette.amber : WatchFacePalette.sand

                    ZStack {
                        SolarHorizonArc()
                            .stroke(Color.white.opacity(state.dimmed ? 0.08 : 0.15), style: StrokeStyle(lineWidth: 1.5 * u, lineCap: .round))
                        SolarHorizonArc()
                            .trim(from: 0, to: CGFloat(t))
                            .stroke(arcTint.opacity(state.dimmed ? 0.28 : 0.58), style: StrokeStyle(lineWidth: 1.8 * u, lineCap: .round))

                        ZStack {
                            if state.listeningPulse {
                                Circle()
                                    .stroke(WatchFacePalette.amberLight.opacity(state.dimmed ? 0.45 : 0.85), lineWidth: 1.6 * u)
                                    .frame(width: 22 * u, height: 22 * u)
                            }
                            HakoniwaSun(
                                diameter: 15 * u,
                                fill: state.sunFill,
                                attention: state.needsAttention,
                                dimmed: state.dimmed,
                                moon: !state.isDaytime
                            )
                            if state.flagged && state.isRecording {
                                FlagSpark(size: 7.5 * u, dimmed: state.dimmed)
                                    .offset(x: 11 * u, y: -7 * u)
                            }
                        }
                        .position(pt)
                    }
                }
                .frame(height: 40 * u)

                // 2. 居中大时间 + 单行轻信息条（日期 · 天气 · 心率）
                Text(state.timeText)
                    .font(.system(size: 54 * u, weight: .bold, design: .rounded).monospacedDigit())
                    .tracking(-2.3 * u)
                    .foregroundStyle(state.boneInk)
                    .lineLimit(1)
                    .minimumScaleFactor(0.85)

                HStack(spacing: 5 * u) {
                    Text(state.shortDateText)
                        .font(.system(size: 11.5 * u, weight: .semibold, design: .rounded))
                        .foregroundStyle(state.sandInk)
                    if let w = state.weather {
                        Text("·").foregroundStyle(state.mutedInk)
                        WeatherTag(weather: w, state: state, unit: u)
                    }
                    if let hr = state.heartRate, hr > 0 {
                        Text("·").foregroundStyle(state.mutedInk)
                        HeartRateTag(bpm: hr, state: state, unit: u)
                    }
                }
                .padding(.top, 4 * u)

                Spacer(minLength: 6 * u)

                // 3. 下部居中动态主槽（轻点进第 2 页）
                if let card = state.contextCard {
                    Button(action: onTapContext) {
                        VStack(spacing: 4 * u) {
                            HStack(spacing: 4.5 * u) {
                                if let leading = card.leading {
                                    Text(leading)
                                        .font(.system(size: 13 * u, weight: .bold, design: .rounded).monospacedDigit())
                                        .foregroundStyle(card.accent == .amber ? WatchFacePalette.amberLight.opacity(state.dimmed ? 0.7 : 1) : state.boneInk)
                                }
                                Text(card.title)
                                    .font(.system(size: 12.5 * u, weight: .semibold, design: .rounded))
                                    .foregroundStyle(state.boneInk)
                                    .minimumScaleFactor(0.9)
                                    .lineLimit(1)
                            }

                            if let prog = card.progress {
                                ThinFocusProgressBar(progress: prog, dimmed: state.dimmed, unit: u)
                                    .frame(width: 104 * u)
                            } else if let sub = card.subtitle, !state.dimmed {
                                Text(sub)
                                    .font(.system(size: 11 * u, weight: .medium, design: .rounded))
                                    .foregroundStyle(state.sandInk)
                                    .lineLimit(1)
                            }
                        }
                        .frame(maxWidth: .infinity, minHeight: 44 * u)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }

                Spacer(minLength: 6 * u)

                // 4. 底部极简电量条
                if let battery = state.battery {
                    let ratio = CGFloat(min(100, max(0, battery))) / 100.0
                    let barTint = battery <= 20 ? WatchFacePalette.amber : state.sandInk
                    HStack(spacing: 6 * u) {
                        ZStack(alignment: .leading) {
                            Capsule().fill(Color.white.opacity(state.dimmed ? 0.08 : 0.14))
                            Capsule().fill(barTint).frame(width: max(3 * u, 46 * u * ratio))
                        }
                        .frame(width: 46 * u, height: 3.2 * u)
                        Text("\(battery)%")
                            .font(.system(size: 11 * u, weight: .semibold, design: .rounded).monospacedDigit())
                            .foregroundStyle(state.mutedInk)
                    }
                }
            }
            .padding(.horizontal, WatchUltra2Metrics.horizontalInset * u)
            .padding(.vertical, WatchUltra2Metrics.verticalInset * u)
        }
    }
}
