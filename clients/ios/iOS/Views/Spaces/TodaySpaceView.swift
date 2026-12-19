import SwiftUI

/// 全景日历面板（月历网格 + 选中日详情 + 近 7 天议程；原今日桌面职责已统一归入一级底栏 `MuseTodayView`）。
struct TodaySpaceView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette

    @Environment(\.scenePhase) private var scenePhase
    @State private var editingEvent: CalendarEventItem?
    @State private var creatingNewEvent = false

    private static let weekdays = ["一", "二", "三", "四", "五", "六", "日"]

    var body: some View {
        ZStack {
            MusePageBackdrop()

            if !life.owner {
                VStack(spacing: 14) {
                    Spacer()
                    HakoniwaMark(size: 40, accent: palette.accent)
                    Text("解锁后查看与管理近期日历日程。")
                        .hkFont(15)
                        .foregroundStyle(palette.inkMuted)
                        .spaceTextHalo()
                    SpaceActionPill(label: "解锁箱庭", style: .primary) {
                        HibiHaptics.light()
                        Task { await life.loginWithPasskey() }
                    }
                    Spacer()
                }
            } else {
                ScrollView(showsIndicators: false) {
                    VStack(alignment: .leading, spacing: 22) {
                        if let err = life.spaceErrors[.today] {
                            SpaceStatusBanner(message: err) {
                                Task { await life.loadSpace(.today, force: true) }
                            }
                        }
                        calendarContent
                    }
                    .padding(.horizontal, 18)
                    .padding(.top, 6)
                    .padding(.bottom, 34)
                }
                .hkScrollEdgeSoft(.top)
                .refreshable {
                    await life.loadSpace(.today, force: true)
                }
            }
        }
        .navigationTitle("日历")
        .workShelf(for: .calendar)
        .navigationBarTitleDisplayMode(.large)
        .toolbar {
            if life.owner {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        HibiHaptics.light()
                        creatingNewEvent = true
                    } label: {
                        Image(systemName: "plus")
                    }
                    .accessibilityLabel("新建日程")
                }
            }
        }
        .task(id: scenePhase) {
            guard scenePhase == .active else { return }
            await life.refreshCalendarIfNeeded(force: true)
        }
        .sheet(isPresented: $creatingNewEvent) {
            CalendarEventEditorSheet(
                existing: nil,
                defaultDate: life.calendarSelectedDate
            )
            .environment(life)
            .environment(\.hkPalette, palette)
        }
        .sheet(item: $editingEvent) { ev in
            CalendarEventEditorSheet(existing: ev, defaultDate: ev.date)
                .environment(life)
                .environment(\.hkPalette, palette)
        }
    }

    // MARK: - 全景日历视图（月历网格 + 选中日详情 + 近 7 天议程）

    @ViewBuilder
    private var calendarContent: some View {
        // 月份切换条
        HStack {
            Button {
                shiftMonth(-1)
            } label: {
                Image(systemName: "chevron.left")
                    .hkFont(14, .semibold)
                    .foregroundStyle(palette.inkPrimary)
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("上个月")
            Spacer()
            Text(life.calendarMonth)
                .hkFont(17, .semibold, mono: true)
                .foregroundStyle(palette.inkPrimary)
            Spacer()
            Button {
                shiftMonth(1)
            } label: {
                Image(systemName: "chevron.right")
                    .hkFont(14, .semibold)
                    .foregroundStyle(palette.inkPrimary)
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("下个月")
        }

        // 星期头 + 7 列月历网格
        if let cal = life.calendarSnapshot, cal.month == life.calendarMonth, !cal.cells.isEmpty {
            if let note = cal.sourceNote {
                Text(note).font(.footnote).foregroundStyle(.secondary)
            }
            VStack(spacing: 6) {
                LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 4), count: 7), spacing: 6) {
                    ForEach(Self.weekdays, id: \.self) { w in
                        Text(w)
                            .hkFont(11.5, .medium)
                            .foregroundStyle(palette.inkMuted)
                    }
                    ForEach(cal.cells) { cell in
                        let selected = cell.date == life.calendarSelectedDate
                        Button {
                            Task { await life.loadCalendar(month: life.calendarMonth, selected: cell.date) }
                        } label: {
                            VStack(spacing: 3) {
                                Text("\(cell.day)")
                                    .hkFont(14, selected || cell.isToday ? .semibold : .regular, mono: true)
                                    .foregroundStyle(
                                        selected ? palette.inkButtonText
                                            : (cell.isToday ? palette.accentText : (cell.inMonth ? palette.inkPrimary : palette.inkMuted.opacity(0.4)))
                                    )
                                HStack(spacing: 3) {
                                    if cell.eventCount > 0 {
                                        Circle().fill(selected ? palette.inkButtonText : palette.inkPrimary).frame(width: 4, height: 4)
                                    }
                                    if cell.markerCount > 0 {
                                        Circle().fill(palette.accent).frame(width: 4, height: 4)
                                    }
                                }
                                .frame(height: 5)
                            }
                            .frame(maxWidth: .infinity, minHeight: 38)
                            .background(
                                selected ? palette.inkButtonFill : Color.clear,
                                in: RoundedRectangle(cornerRadius: 8, style: .continuous)
                            )
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
            .padding(12)
            .background(palette.surface, in: RoundedRectangle(cornerRadius: 20, style: .continuous))

            // 选中日期详情
            if let detail = cal.selectedDetail, detail.date == life.calendarSelectedDate {
                VStack(alignment: .leading, spacing: 12) {
                    HStack {
                        SpaceSectionTitle(title: "\(detail.date) 安排", count: detail.events.count + detail.markers.count)
                        Button("+ 记一条") {
                            creatingNewEvent = true
                        }
                        .hkFont(12.5, .semibold)
                        .foregroundStyle(palette.accentText)
                        .frame(minHeight: 44)
                        .contentShape(Rectangle())
                        .buttonStyle(.plain)
                    }
                    if detail.events.isEmpty && detail.markers.isEmpty {
                        Text(cal.emptyDayText)
                            .hkFont(14)
                            .foregroundStyle(palette.inkMuted)
                    } else {
                        ForEach(detail.events) { ev in
                            calendarEventRow(ev)
                        }
                        ForEach(detail.markers) { mk in
                            HStack(spacing: 8) {
                                Circle().fill(palette.accent).frame(width: 6, height: 6)
                                Text(mk.displayTitle)
                                    .hkFont(14)
                                    .foregroundStyle(palette.inkSecondary)
                                Spacer()
                                if !mk.badge.isEmpty {
                                    Text(mk.badge)
                                        .hkFont(11.5)
                                        .foregroundStyle(palette.inkMuted)
                                }
                            }
                        }
                    }
                }
            }

            // 近 7 天议程
            let upcoming = cal.agenda7d.filter { !$0.events.isEmpty || !$0.markers.isEmpty }
            if !upcoming.isEmpty {
                SpaceThinRule()
                VStack(alignment: .leading, spacing: 14) {
                    SpaceSectionTitle(title: "近 7 天议程", count: upcoming.count)
                    ForEach(upcoming) { day in
                        VStack(alignment: .leading, spacing: 8) {
                            Text([day.relLabel, day.date, day.weekdayLabel].filter { !$0.isEmpty }.joined(separator: " · "))
                                .hkFont(12.5, .semibold, mono: true)
                                .foregroundStyle(day.isToday ? palette.accentText : palette.inkMuted)
                            ForEach(day.events) { ev in
                                calendarEventRow(ev)
                            }
                        }
                    }
                }
            }
        } else if life.spaceLoading.contains(.today) {
            ProgressView().tint(palette.inkMuted).frame(maxWidth: .infinity, minHeight: 160)
        } else {
            Text("日历数据加载中或暂时读不到。")
                .hkFont(14)
                .foregroundStyle(palette.inkMuted)
        }
    }

    private func calendarEventRow(_ ev: CalendarEventItem) -> some View {
        Button {
            if ev.editable { editingEvent = ev }
        } label: {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Text(ev.allDay ? "全天" : (ev.startTime.isEmpty ? "日程" : ev.startTime))
                    .hkFont(13, .semibold, mono: true)
                    .foregroundStyle(palette.inkSecondary)
                    .frame(width: 48, alignment: .leading)
                VStack(alignment: .leading, spacing: 2) {
                    Text(ev.title)
                        .hkFont(15, .medium)
                        .foregroundStyle(palette.inkPrimary)
                    let sub = [ev.location, ev.sourceLabel].filter { !$0.isEmpty }.joined(separator: " · ")
                    if !sub.isEmpty {
                        Text(sub)
                            .hkFont(12.5)
                            .foregroundStyle(palette.inkMuted)
                    }
                }
                Spacer()
                if ev.editable {
                    Image(systemName: "pencil")
                        .hkFont(12)
                        .foregroundStyle(palette.inkMuted)
                }
            }
            .padding(.vertical, 4)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func shiftMonth(_ delta: Int) {
        let fmt = DateFormatter()
        fmt.calendar = Calendar(identifier: .gregorian)
        fmt.locale = Locale(identifier: "en_US_POSIX")
        fmt.dateFormat = "yyyy-MM"
        let base = fmt.date(from: life.calendarMonth) ?? Date()
        guard let next = Calendar.current.date(byAdding: .month, value: delta, to: base) else { return }
        let m = fmt.string(from: next)
        Task { await life.loadCalendar(month: m, selected: "\(m)-01") }
    }
}

/// 原生日程新建 / 编辑 / 删除表单。
struct CalendarEventEditorSheet: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss

    let existing: CalendarEventItem?
    @State private var title: String
    @State private var date: Date
    @State private var allDay: Bool
    @State private var startTime: Date
    @State private var endTime: Date
    @State private var location: String
    @State private var note: String
    @State private var saving = false
    @State private var deleting = false
    @State private var confirmingDelete = false
    @State private var errText: String?

    init(existing: CalendarEventItem?, defaultDate: String) {
        self.existing = existing
        _title = State(initialValue: existing?.title ?? "")
        let parsedDate = Self.parseDate(existing?.date ?? defaultDate) ?? Date()
        _date = State(initialValue: parsedDate)
        _allDay = State(initialValue: existing?.allDay ?? false)
        _startTime = State(initialValue: Self.parseTime(existing?.startTime ?? "10:00", on: parsedDate))
        _endTime = State(initialValue: Self.parseTime(existing?.endTime ?? "11:00", on: parsedDate))
        _location = State(initialValue: existing?.location ?? "")
        _note = State(initialValue: existing?.description ?? "")
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    if let errText {
                        Text(errText).hkFont(13).foregroundStyle(palette.coral)
                    }
                    TextField("日程标题", text: $title)
                        .hkFont(17, .semibold)
                        .padding(12)
                        .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))

                    VStack(spacing: 10) {
                        DatePicker("日期", selection: $date, displayedComponents: .date)
                        Toggle("全天", isOn: $allDay)
                        if !allDay {
                            DatePicker("开始时间", selection: $startTime, displayedComponents: .hourAndMinute)
                                .onChange(of: startTime) { _, nextStart in
                                    if endTime <= nextStart {
                                        endTime = Calendar.current.date(byAdding: .hour, value: 1, to: nextStart)
                                            ?? nextStart.addingTimeInterval(3600)
                                    }
                                }
                            DatePicker("结束时间", selection: $endTime, displayedComponents: .hourAndMinute)
                        }
                    }
                    .padding(14)
                    .background(palette.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))

                    TextField("地点（选填）", text: $location)
                        .hkFont(15)
                        .padding(12)
                        .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))

                    TextField("备注（选填）", text: $note, axis: .vertical)
                        .hkFont(15)
                        .lineLimit(2...5)
                        .padding(12)
                        .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))

                    if let existing, existing.editable {
                        Button(deleting ? "删除中…" : "删除这条日程", role: .destructive) {
                            confirmingDelete = true
                        }
                        .hkFont(14.5, .medium)
                        .frame(minHeight: 44)
                        .contentShape(Rectangle())
                        .disabled(deleting || saving)
                        .padding(.top, 8)
                    }
                }
                .padding(18)
            }
            .scrollDismissesKeyboard(.interactively)
            .hkKeyboardDismissToolbar()
            .background(palette.canvas.ignoresSafeArea())
            .navigationTitle(existing == nil ? "新建日程" : "编辑日程")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                        .disabled(saving || deleting)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(saving ? "保存中…" : "保存") { save() }
                        .disabled(saving || deleting || title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .confirmationDialog("删除这条日程？", isPresented: $confirmingDelete, titleVisibility: .visible) {
                Button("确认删除", role: .destructive) {
                    guard let existing, !deleting else { return }
                    deleting = true
                    errText = nil
                    Task {
                        let ok = await life.deleteCalendarEvent(id: existing.id)
                        deleting = false
                        if ok {
                            dismiss()
                        } else {
                            errText = life.spaceErrors[.today] ?? "删除日程失败，请稍后再试"
                        }
                    }
                }
                Button("取消", role: .cancel) {}
            } message: {
                Text("删除后将从日历移除「\(existing?.title ?? title)」。")
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .tint(palette.accent)
    }

    private func save() {
        let st = Self.formatTime(startTime)
        let et = Self.formatTime(endTime)
        if !allDay, et <= st {
            errText = "结束时间需要晚于开始时间"
            return
        }
        saving = true
        errText = nil
        let dateStr = HakoniwaModel.todayDateString(from: date)
        Task {
            do {
                try await life.saveCalendarEvent(
                    id: existing?.id,
                    title: title.trimmingCharacters(in: .whitespacesAndNewlines),
                    date: dateStr,
                    allDay: allDay,
                    startTime: st,
                    endTime: et,
                    location: location.trimmingCharacters(in: .whitespacesAndNewlines),
                    description: note.trimmingCharacters(in: .whitespacesAndNewlines)
                )
                dismiss()
            } catch {
                errText = error.localizedDescription
            }
            saving = false
        }
    }

    private static func parseDate(_ s: String) -> Date? {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd"
        return f.date(from: s)
    }

    private static func parseTime(_ hhmm: String, on day: Date) -> Date {
        let parts = hhmm.split(separator: ":").compactMap { Int($0) }
        guard parts.count >= 2 else { return day }
        return Calendar.current.date(bySettingHour: parts[0], minute: parts[1], second: 0, of: day) ?? day
    }

    private static func formatTime(_ d: Date) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "HH:mm"
        return f.string(from: d)
    }
}
