import SwiftUI

// MARK: - 52 周阅读节律热力图数据（与 iOS `BookReadingInsightsView.swift` 同算法）

struct MacReadingHeatmapData: Sendable {
    struct WeekColumn: Identifiable, Sendable {
        let id: Int
        let monthHeader: String?
        let dayIndices: [Int]
    }

    let totalDays: Int
    let minutes: [Int]
    let dateStrings: [String]
    let weeks: [WeekColumn]
    let weekdayLabels: [String]
    let activeDaysCount: Int
    let peakDay: (day: String, minutes: Int)?
    let q95Minutes: Double
    let monthlyMinutes: [(label: String, minutes: Int)]

    private static let dayFormatter: DateFormatter = {
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier: "en_US_POSIX")
        fmt.dateFormat = "yyyy-MM-dd"
        return fmt
    }()

    private static let monthFormatter: DateFormatter = {
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier: "zh_Hans_CN")
        fmt.dateFormat = "M月"
        return fmt
    }()

    static func formatDuration(_ seconds: Int) -> String {
        let clamped = max(0, seconds)
        if clamped == 0 { return "0 分钟" }
        if clamped < 3600 {
            return "\(max(1, (clamped + 30) / 60)) 分钟"
        }
        return String(format: "%.1f 小时", Double(clamped) / 3600.0)
    }

    static func from(daily: [BookReadingStats.DailyPoint], referenceDate: Date = Date()) -> MacReadingHeatmapData {
        let cal = Calendar.current
        let today = cal.startOfDay(for: referenceDate)
        let fmt = dayFormatter
        fmt.timeZone = cal.timeZone
        let monthFmt = monthFormatter
        monthFmt.timeZone = cal.timeZone

        var secondsByDay: [String: Int] = [:]
        for pt in daily {
            secondsByDay[pt.day, default: 0] += max(0, pt.seconds)
        }

        let weekday = cal.component(.weekday, from: today)
        let offsetFromWeekStart = (weekday - cal.firstWeekday + 7) % 7
        let totalDays = 52 * 7 + offsetFromWeekStart + 1
        let startDate = cal.date(byAdding: .day, value: -(totalDays - 1), to: today) ?? today

        var minutes: [Int] = []
        var dateStrings: [String] = []
        minutes.reserveCapacity(totalDays)
        dateStrings.reserveCapacity(totalDays)

        var monthBuckets: [String: (date: Date, minutes: Int)] = [:]
        var peak: (day: String, minutes: Int)?
        var activeCount = 0

        for idx in 0..<totalDays {
            let d = cal.date(byAdding: .day, value: idx, to: startDate) ?? today
            let key = fmt.string(from: d)
            let secs = secondsByDay[key] ?? 0
            let mins = secs > 0 ? max(1, (secs + 30) / 60) : 0
            minutes.append(mins)
            dateStrings.append(key)
            if mins > 0 {
                activeCount += 1
                if peak == nil || mins > peak!.minutes {
                    peak = (key, mins)
                }
            }
            let mk = String(key.prefix(7))
            monthBuckets[mk, default: (d, 0)].minutes += mins
        }

        let sortedNonZero = minutes.filter { $0 > 0 }.sorted()
        let q95: Double
        if sortedNonZero.isEmpty {
            q95 = 30
        } else {
            let pIdx = min(sortedNonZero.count - 1, Int((Double(sortedNonZero.count - 1) * 0.95).rounded()))
            q95 = max(10, Double(sortedNonZero[pIdx]))
        }

        let weekCount = (totalDays + 6) / 7
        var weeks: [WeekColumn] = []
        weeks.reserveCapacity(weekCount)
        var lastShownMonth = -1

        for col in 0..<weekCount {
            let firstDayIdx = col * 7
            let colDate = cal.date(byAdding: .day, value: firstDayIdx, to: startDate) ?? startDate
            let m = cal.component(.month, from: colDate)
            let dayOfMonth = cal.component(.day, from: colDate)
            var header: String?
            if (col == 0 && dayOfMonth <= 14) || (m != lastShownMonth && dayOfMonth <= 10) {
                header = monthFmt.string(from: colDate)
                lastShownMonth = m
            }
            let indices = (0..<7).map { row -> Int in
                let di = firstDayIdx + row
                return di < totalDays ? di : -1
            }
            weeks.append(WeekColumn(id: col, monthHeader: header, dayIndices: indices))
        }

        let zhWeekSymbols = ["日", "一", "二", "三", "四", "五", "六"]
        let weekdayLabels = (0..<7).map { row in
            let symIdx = (cal.firstWeekday - 1 + row) % 7
            return (row == 1 || row == 3 || row == 5) ? zhWeekSymbols[symIdx] : ""
        }

        let sortedMonths = monthBuckets.values
            .sorted { $0.date < $1.date }
            .suffix(12)
            .map { (monthFmt.string(from: $0.date), $0.minutes) }

        return MacReadingHeatmapData(
            totalDays: totalDays,
            minutes: minutes,
            dateStrings: dateStrings,
            weeks: weeks,
            weekdayLabels: weekdayLabels,
            activeDaysCount: activeCount,
            peakDay: peak,
            q95Minutes: q95,
            monthlyMinutes: Array(sortedMonths)
        )
    }

    func heatLevel(for minutes: Int) -> Int {
        guard minutes > 0 else { return 0 }
        let ratio = Double(minutes) / max(10, q95Minutes)
        switch ratio {
        case ..<0.25: return 1
        case ..<0.50: return 2
        case ..<0.80: return 3
        default: return 4
        }
    }
}

// MARK: - 阅读统计与 52 周热力图面板（遵循 user-taste：大数字小灰字、无多余框）

struct MacReadingInsightsView: View {
    @Environment(ShuxiModel.self) private var life
    let stats: BookReadingStats
    let onOpenBook: (Int) -> Void

    @State private var selectedDayIdx: Int?
    @State private var hoveredDayIdx: Int?
    @State private var hoveredMonthOffset: Int?
    private let cellSize: CGFloat = 12
    private let cellGap: CGFloat = 3.5

    var body: some View {
        let heat = MacReadingHeatmapData.from(daily: stats.daily)
        let activeDayIdx = hoveredDayIdx ?? selectedDayIdx
        let hours = Double(stats.totalSeconds) / 3600.0

        ScrollView {
            VStack(alignment: .leading, spacing: 32) {
                // 顶部大数字指标条（煤炉/箱庭式：无外框，大数字等宽 + 小灰说明）
                HStack(alignment: .top, spacing: 44) {
                    metricBlock(
                        value: hours >= 1 ? String(format: "%.1f", hours) : "\(max(0, stats.totalSeconds / 60))",
                        unit: hours >= 1 ? "小时" : "分钟",
                        label: "累计阅读时长"
                    )
                    metricBlock(value: "\(heat.activeDaysCount)", unit: "天", label: "近一年有阅读")
                    metricBlock(value: "\(stats.streakDays)", unit: "天", label: "当前连续")
                    metricBlock(value: "\(stats.finishedBooks)", unit: "本", label: "已读完")
                    metricBlock(value: "\(stats.totalHighlights)", unit: "条", label: "累计划线")
                }

                Divider().overlay(MacShuxiTheme.hairline)

                // 52 周热力图
                VStack(alignment: .leading, spacing: 12) {
                    HStack {
                        Text("52 周阅读节律")
                            .font(.system(size: 16, weight: .semibold))
                            .foregroundStyle(MacShuxiTheme.label)
                        Spacer()
                        if let idx = activeDayIdx, idx >= 0, idx < heat.dateStrings.count {
                            Text("\(heat.dateStrings[idx]) · \(heat.minutes[idx]) 分钟")
                                .font(.system(size: 12.5, weight: .medium, design: .monospaced))
                                .foregroundStyle(MacShuxiTheme.accentAdaptive)
                        } else if let peak = heat.peakDay {
                            Text("最专注：\(peak.day) · \(peak.minutes) 分钟")
                                .font(.system(size: 12, design: .monospaced))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                        }
                    }

                    HStack(alignment: .top, spacing: 8) {
                        VStack(spacing: cellGap) {
                            Text("").font(.system(size: 9.5)).frame(height: 14)
                            ForEach(0..<7, id: \.self) { row in
                                Text(heat.weekdayLabels[row])
                                    .font(.system(size: 10))
                                    .foregroundStyle(MacShuxiTheme.labelTertiary)
                                    .frame(width: 16, height: cellSize)
                            }
                        }

                        ScrollViewReader { proxy in
                            ScrollView(.horizontal, showsIndicators: false) {
                                LazyHStack(alignment: .top, spacing: cellGap) {
                                    ForEach(heat.weeks) { week in
                                        VStack(alignment: .leading, spacing: cellGap) {
                                            Text(week.monthHeader ?? "")
                                                .font(.system(size: 10, weight: .medium))
                                                .foregroundStyle(MacShuxiTheme.labelTertiary)
                                                .lineLimit(1)
                                                .fixedSize(horizontal: true, vertical: false)
                                                .frame(width: cellSize, height: 14, alignment: .leading)

                                            ForEach(0..<7, id: \.self) { row in
                                                let dayIdx = week.dayIndices[row]
                                                if dayIdx >= 0, dayIdx < heat.minutes.count {
                                                    let lvl = heat.heatLevel(for: heat.minutes[dayIdx])
                                                    RoundedRectangle(cornerRadius: 2.5, style: .continuous)
                                                        .fill(heatColor(level: lvl))
                                                        .frame(width: cellSize, height: cellSize)
                                                        .overlay {
                                                            if activeDayIdx == dayIdx {
                                                                RoundedRectangle(cornerRadius: 2.5, style: .continuous)
                                                                    .strokeBorder(MacShuxiTheme.label, lineWidth: 1.2)
                                                            }
                                                        }
                                                        .onHover { isOver in
                                                            hoveredDayIdx = isOver ? dayIdx : (hoveredDayIdx == dayIdx ? nil : hoveredDayIdx)
                                                        }
                                                        .onTapGesture {
                                                            selectedDayIdx = (selectedDayIdx == dayIdx) ? nil : dayIdx
                                                        }
                                                } else {
                                                    Color.clear.frame(width: cellSize, height: cellSize)
                                                }
                                            }
                                        }
                                        .id(week.id)
                                    }
                                }
                            }
                            .onAppear {
                                if let last = heat.weeks.last?.id {
                                    proxy.scrollTo(last, anchor: .trailing)
                                }
                            }
                        }
                    }

                    HStack(spacing: 5) {
                        Spacer()
                        Text("少").font(.system(size: 10.5)).foregroundStyle(MacShuxiTheme.labelTertiary)
                        ForEach(0...4, id: \.self) { lvl in
                            RoundedRectangle(cornerRadius: 2, style: .continuous)
                                .fill(heatColor(level: lvl))
                                .frame(width: 10, height: 10)
                        }
                        Text("多").font(.system(size: 10.5)).foregroundStyle(MacShuxiTheme.labelTertiary)
                    }
                }

                Divider().overlay(MacShuxiTheme.hairline)

                // 下半区：左 12 个月分布，右 陪伴最久书目
                HStack(alignment: .top, spacing: 40) {
                    VStack(alignment: .leading, spacing: 14) {
                        HStack {
                            Text("近 12 个月时长分布")
                                .font(.system(size: 15, weight: .semibold))
                                .foregroundStyle(MacShuxiTheme.label)
                            Spacer()
                            if let idx = hoveredMonthOffset, heat.monthlyMinutes.indices.contains(idx) {
                                let m = heat.monthlyMinutes[idx]
                                Text("\(m.label) · \(MacReadingHeatmapData.formatDuration(m.minutes * 60))")
                                    .font(.system(size: 12, weight: .medium, design: .monospaced))
                                    .foregroundStyle(MacShuxiTheme.accentAdaptive)
                            }
                        }
                        if !heat.monthlyMinutes.contains(where: { $0.minutes > 0 }) {
                            Text("暂无月度阅读分布")
                                .font(.system(size: 13))
                                .foregroundStyle(MacShuxiTheme.labelTertiary)
                        } else {
                            let maxM = max(1, heat.monthlyMinutes.map(\.minutes).max() ?? 1)
                            HStack(alignment: .bottom, spacing: 8) {
                                ForEach(Array(heat.monthlyMinutes.enumerated()), id: \.offset) { offset, m in
                                    let isHovered = hoveredMonthOffset == offset
                                    let isPeak = m.minutes > 0 && m.minutes == maxM
                                    let h = max(4, CGFloat(m.minutes) / CGFloat(maxM) * 92)
                                    VStack(spacing: 5) {
                                        RoundedRectangle(cornerRadius: 3, style: .continuous)
                                            .fill(isHovered || isPeak ? MacShuxiTheme.accentAdaptive : MacShuxiTheme.label.opacity(0.22))
                                            .frame(maxWidth: .infinity)
                                            .frame(height: h)
                                        Text(m.label.replacingOccurrences(of: "月", with: ""))
                                            .font(.system(size: 10, design: .monospaced))
                                            .foregroundStyle(isHovered ? MacShuxiTheme.accentAdaptive : MacShuxiTheme.labelTertiary)
                                    }
                                    .contentShape(Rectangle())
                                    .onHover { isOver in
                                        hoveredMonthOffset = isOver ? offset : (hoveredMonthOffset == offset ? nil : hoveredMonthOffset)
                                    }
                                }
                            }
                            .frame(height: 116, alignment: .bottom)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)

                    VStack(alignment: .leading, spacing: 12) {
                        Text("陪伴最久")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(MacShuxiTheme.label)
                        if stats.topBooks.isEmpty {
                            Text("读几本书后这里会记录陪伴最久的作品。")
                                .font(.system(size: 13))
                                .foregroundStyle(MacShuxiTheme.labelTertiary)
                        } else {
                            ForEach(stats.topBooks.prefix(5)) { bk in
                                Button {
                                    onOpenBook(bk.id)
                                } label: {
                                    HStack(spacing: 12) {
                                        if let matched = life.books.library.first(where: { $0.id == bk.id }) {
                                            MacBookCover(book: matched)
                                                .frame(width: 28, height: 42)
                                        } else {
                                            RoundedRectangle(cornerRadius: 4, style: .continuous)
                                                .fill(MacShuxiTheme.surfaceSubtle)
                                                .frame(width: 28, height: 42)
                                        }
                                        VStack(alignment: .leading, spacing: 2) {
                                            Text(bk.title.isEmpty ? "未命名 #\(bk.id)" : bk.title)
                                                .font(.system(size: 13.5, weight: .medium))
                                                .foregroundStyle(MacShuxiTheme.label)
                                                .lineLimit(1)
                                            Text("\(Int((min(max(bk.fraction, 0), 1) * 100).rounded()))%")
                                                .font(.system(size: 11, design: .monospaced))
                                                .foregroundStyle(MacShuxiTheme.labelTertiary)
                                        }
                                        Spacer()
                                        Text(MacReadingHeatmapData.formatDuration(bk.totalSeconds))
                                            .font(.system(size: 12, weight: .medium, design: .monospaced))
                                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                                    }
                                    .padding(.vertical, 4)
                                    .contentShape(Rectangle())
                                }
                                .buttonStyle(.plain)
                                Divider().overlay(MacShuxiTheme.hairline.opacity(0.6))
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            .padding(.horizontal, 36)
            .padding(.vertical, 28)
        }
    }

    private func metricBlock(value: String, unit: String, label: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline, spacing: 4) {
                Text(value)
                    .font(.system(size: 30, weight: .bold, design: .monospaced))
                    .foregroundStyle(MacShuxiTheme.label)
                Text(unit)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
            }
            Text(label)
                .font(.system(size: 12))
                .foregroundStyle(MacShuxiTheme.labelTertiary)
        }
    }

    private func heatColor(level: Int) -> Color {
        switch level {
        case 1: return MacShuxiTheme.accentAdaptive.opacity(0.26)
        case 2: return MacShuxiTheme.accentAdaptive.opacity(0.48)
        case 3: return MacShuxiTheme.accentAdaptive.opacity(0.72)
        case 4: return MacShuxiTheme.accentAdaptive.opacity(0.96)
        default: return MacShuxiTheme.surfaceSubtle
        }
    }
}
