import SwiftUI

// MARK: - 52 周阅读节律热力图数据（移植自 Aidoku HeatmapData + HeatmapView 分位数分桶）

struct ReadingHeatmapData: Sendable {
    struct WeekColumn: Identifiable, Sendable {
        let id: Int
        let monthHeader: String?
        let dayIndices: [Int] // 7 行；< 0 表示超出 today 的未来占位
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

    static func formatDurationShort(_ seconds: Int) -> String {
        let clamped = max(0, seconds)
        if clamped == 0 { return "0分" }
        if clamped < 3600 {
            return "\(max(1, (clamped + 30) / 60))分"
        }
        return String(format: "%.1f时", Double(clamped) / 3600.0)
    }

    static func from(daily: [BookReadingStats.DailyPoint], referenceDate: Date = Date()) -> ReadingHeatmapData {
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
            let pIdx = min(sortedNonZero.count - 1, Int(Double(sortedNonZero.count - 1) * 0.95))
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

        return ReadingHeatmapData(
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

struct ReadingHeatmapView: View {
    @Environment(\.hkPalette) private var palette
    let data: ReadingHeatmapData
    @State private var selectedDayIdx: Int?

    init(daily: [BookReadingStats.DailyPoint]) {
        self.data = ReadingHeatmapData.from(daily: daily)
    }

    init(data: ReadingHeatmapData) {
        self.data = data
    }

    private let cellSize: CGFloat = 11.5
    private let cellGap: CGFloat = 3

    private func cellColor(level: Int) -> Color {
        switch level {
        case 1: return ShuxiTheme.accent.opacity(0.24)
        case 2: return ShuxiTheme.accent.opacity(0.46)
        case 3: return ShuxiTheme.accent.opacity(0.70)
        case 4: return ShuxiTheme.accent.opacity(0.95)
        default: return ShuxiTheme.surfaceSubtle
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline) {
                Text("52 周阅读节律")
                    .hkFont(15, .semibold)
                    .foregroundStyle(palette.inkPrimary)
                Spacer()
                if let idx = selectedDayIdx, idx >= 0, idx < data.dateStrings.count {
                    Text("\(data.dateStrings[idx]) · \(data.minutes[idx]) 分钟")
                        .hkFont(12, .medium, mono: true)
                        .foregroundStyle(ShuxiTheme.accent)
                } else if let peak = data.peakDay {
                    Text("最专注 \(peak.day) · \(peak.minutes)分")
                        .hkFont(11.5, mono: true)
                        .foregroundStyle(palette.inkMuted)
                } else {
                    Text("近一年活跃 \(data.activeDaysCount) 天")
                        .hkFont(12, mono: true)
                        .foregroundStyle(palette.inkMuted)
                }
            }

            HStack(alignment: .top, spacing: 6) {
                VStack(spacing: cellGap) {
                    Text("").font(.system(size: 9)).frame(height: 12)
                    ForEach(0..<7, id: \.self) { row in
                        Text(data.weekdayLabels[row])
                            .font(.system(size: 9.5))
                            .foregroundStyle(palette.inkMuted)
                            .frame(width: 14, height: cellSize)
                    }
                }

                ScrollViewReader { proxy in
                    ScrollView(.horizontal, showsIndicators: false) {
                        LazyHStack(alignment: .top, spacing: cellGap) {
                            ForEach(data.weeks) { week in
                                VStack(alignment: .leading, spacing: cellGap) {
                                    Text(week.monthHeader ?? "")
                                        .font(.system(size: 9.5, weight: .medium))
                                        .foregroundStyle(palette.inkMuted)
                                        .lineLimit(1)
                                        .fixedSize(horizontal: true, vertical: false)
                                        .frame(width: cellSize, height: 12, alignment: .leading)

                                    ForEach(0..<7, id: \.self) { row in
                                        let dayIdx = week.dayIndices[row]
                                        if dayIdx >= 0, dayIdx < data.minutes.count {
                                            let lvl = data.heatLevel(for: data.minutes[dayIdx])
                                            RoundedRectangle(cornerRadius: 2.5, style: .continuous)
                                                .fill(cellColor(level: lvl))
                                                .frame(width: cellSize, height: cellSize)
                                                .overlay {
                                                    if selectedDayIdx == dayIdx {
                                                        RoundedRectangle(cornerRadius: 2.5, style: .continuous)
                                                            .strokeBorder(palette.inkPrimary, lineWidth: 1.2)
                                                    }
                                                }
                                                .onTapGesture {
                                                    HibiHaptics.selection()
                                                    selectedDayIdx = (selectedDayIdx == dayIdx) ? nil : dayIdx
                                                }
                                                .accessibilityLabel("\(data.dateStrings[dayIdx])，阅读 \(data.minutes[dayIdx]) 分钟")
                                        } else {
                                            Color.clear.frame(width: cellSize, height: cellSize)
                                        }
                                    }
                                }
                                .id(week.id)
                            }
                        }
                        .padding(.trailing, 2)
                    }
                    .onAppear {
                        if let last = data.weeks.last?.id {
                            proxy.scrollTo(last, anchor: .trailing)
                        }
                    }
                }
            }

            HStack(spacing: 4) {
                Spacer()
                Text("少").font(.system(size: 10)).foregroundStyle(palette.inkMuted)
                ForEach(0...4, id: \.self) { lvl in
                    RoundedRectangle(cornerRadius: 2, style: .continuous)
                        .fill(cellColor(level: lvl))
                        .frame(width: 9, height: 9)
                }
                Text("多").font(.system(size: 10)).foregroundStyle(palette.inkMuted)
            }
        }
    }
}

// MARK: - 无框阅读统计主视图（对齐 MacReadingInsightsView：大数字 + 极细分隔线 + 零卡片套娃）

struct BookReadingInsightsContentView: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.hkPalette) private var palette

    let stats: BookReadingStats
    let onSelectBook: (Int) -> Void

    @State private var selectedMonthOffset: Int?

    var body: some View {
        let heat = ReadingHeatmapData.from(daily: stats.daily)
        let hours = Double(stats.totalSeconds) / 3600.0
        let months = heat.monthlyMinutes
        let maxMonthMin = max(1, months.map(\.minutes).max() ?? 1)
        let hasMonthly = months.contains { $0.minutes > 0 }

        VStack(alignment: .leading, spacing: 26) {
            // 1) 无框等宽大数字指标区（只展示一遍，消灭数据复读）
            VStack(alignment: .leading, spacing: 18) {
                HStack(alignment: .top, spacing: 24) {
                    metricBlock(
                        value: hours >= 1 ? String(format: "%.1f", hours) : "\(max(0, stats.totalSeconds / 60))",
                        unit: hours >= 1 ? "小时" : "分钟",
                        label: "累计阅读",
                        large: true
                    )
                    metricBlock(value: "\(heat.activeDaysCount)", unit: "天", label: "近一年有阅读", large: true)
                }

                HStack(alignment: .top, spacing: 24) {
                    metricBlock(value: "\(stats.streakDays)", unit: "天", label: "当前连续", large: false)
                    metricBlock(value: "\(stats.finishedBooks)", unit: "本", label: "已读完", large: false)
                    metricBlock(value: "\(stats.totalHighlights)", unit: "条", label: "划线笔记", large: false)
                }
            }

            Rectangle().fill(ShuxiTheme.hairline).frame(height: 0.5)

            // 2) 52 周热力图（无外框，自适应 ShuxiTheme.accent）
            ReadingHeatmapView(data: heat)

            Rectangle().fill(ShuxiTheme.hairline).frame(height: 0.5)

            // 3) 近 12 个月时长分布（无外框，单柱图，点击查看具体月份）
            VStack(alignment: .leading, spacing: 12) {
                HStack(alignment: .firstTextBaseline) {
                    Text("近 12 个月节奏")
                        .hkFont(15, .semibold)
                        .foregroundStyle(palette.inkPrimary)
                    Spacer()
                    if let sel = selectedMonthOffset, months.indices.contains(sel) {
                        Text("\(months[sel].label) · \(ReadingHeatmapData.formatDurationShort(months[sel].minutes * 60))")
                            .hkFont(12, .medium, mono: true)
                            .foregroundStyle(ShuxiTheme.accent)
                    }
                }

                if !hasMonthly {
                    Text("暂无月度阅读分布")
                        .hkFont(13)
                        .foregroundStyle(palette.inkMuted)
                } else {
                    HStack(alignment: .bottom, spacing: 6) {
                        ForEach(Array(months.enumerated()), id: \.offset) { offset, m in
                            let isSelected = selectedMonthOffset == offset
                            let isPeak = m.minutes > 0 && m.minutes == maxMonthMin
                            let h = max(4, CGFloat(m.minutes) / CGFloat(maxMonthMin) * 76)
                            VStack(spacing: 4) {
                                RoundedRectangle(cornerRadius: 2.5, style: .continuous)
                                    .fill(isSelected || isPeak ? ShuxiTheme.accent : palette.inkPrimary.opacity(0.22))
                                    .frame(maxWidth: .infinity)
                                    .frame(height: h)
                                Text(m.label.replacingOccurrences(of: "月", with: ""))
                                    .font(.system(size: 9.5, design: .monospaced))
                                    .foregroundStyle(isSelected ? ShuxiTheme.accent : palette.inkMuted)
                            }
                            .contentShape(Rectangle())
                            .onTapGesture {
                                HibiHaptics.selection()
                                selectedMonthOffset = (selectedMonthOffset == offset) ? nil : offset
                            }
                        }
                    }
                    .frame(height: 98, alignment: .bottom)
                }
            }

            if !stats.topBooks.isEmpty {
                Rectangle().fill(ShuxiTheme.hairline).frame(height: 0.5)

                // 4) 陪伴最久（唯一书单，无卡片，细线分隔）
                VStack(alignment: .leading, spacing: 4) {
                    Text("陪伴最久")
                        .hkFont(15, .semibold)
                        .foregroundStyle(palette.inkPrimary)
                        .padding(.bottom, 6)

                    ForEach(Array(stats.topBooks.prefix(8).enumerated()), id: \.element.id) { idx, bk in
                        Button {
                            HibiHaptics.selection()
                            onSelectBook(bk.id)
                        } label: {
                            HStack(spacing: 12) {
                                if let matched = life.books.library.first(where: { $0.id == bk.id }) {
                                    BookCoverView(book: matched)
                                        .frame(width: 28, height: 42)
                                        .clipShape(RoundedRectangle(cornerRadius: 4, style: .continuous))
                                } else {
                                    RoundedRectangle(cornerRadius: 4, style: .continuous)
                                        .fill(ShuxiTheme.surfaceSubtle)
                                        .frame(width: 28, height: 42)
                                        .overlay {
                                            Text(bk.title.prefix(1))
                                                .font(.caption2.weight(.semibold))
                                                .foregroundStyle(palette.inkSecondary)
                                        }
                                }
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(bk.title.isEmpty ? "未命名 #\(bk.id)" : bk.title)
                                        .hkFont(14, .medium)
                                        .foregroundStyle(palette.inkPrimary)
                                        .lineLimit(1)
                                    let sub = [bk.authors, bookPercent(bk.fraction)].filter { !$0.isEmpty }.joined(separator: " · ")
                                    Text(sub)
                                        .hkFont(11.5, mono: true)
                                        .foregroundStyle(palette.inkMuted)
                                        .lineLimit(1)
                                }
                                Spacer(minLength: 8)
                                Text(ReadingHeatmapData.formatDurationShort(bk.totalSeconds))
                                    .hkFont(12.5, .medium, mono: true)
                                    .foregroundStyle(palette.inkSecondary)
                            }
                            .padding(.vertical, 8)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        if idx < min(stats.topBooks.count, 8) - 1 {
                            Rectangle().fill(ShuxiTheme.hairline).frame(height: 0.5).padding(.leading, 40)
                        }
                    }
                }
            }
        }
    }

    private func metricBlock(value: String, unit: String, label: String, large: Bool) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(alignment: .firstTextBaseline, spacing: 3) {
                Text(value)
                    .hkFont(large ? 28 : 20, .bold, mono: true)
                    .foregroundStyle(palette.inkPrimary)
                Text(unit)
                    .hkFont(large ? 13 : 11.5, .medium)
                    .foregroundStyle(palette.inkSecondary)
            }
            Text(label)
                .hkFont(11.5)
                .foregroundStyle(palette.inkMuted)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}
