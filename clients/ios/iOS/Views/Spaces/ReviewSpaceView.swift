import AVFoundation
import Charts
import MapKit
import SwiftUI

/// 足迹与复盘（作为「更多」二级页推入，原生液态玻璃分段胶囊切换：足迹地图 / 日页 / 节律 / 录音）。
struct ReviewSpaceView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette

    enum Workbench: String, CaseIterable, Identifiable, Hashable {
        case overview, footprints, rhythm, audio
        var id: String { rawValue }
        var title: String {
            switch self {
            case .overview: "日页"
            case .footprints: "足迹"
            case .rhythm: "节律"
            case .audio: "录音"
            }
        }
    }

    @State private var board: Workbench
    @State private var showDatePicker = false
    @State private var pickedDate = Date()
    @State private var footprintSpan = 1
    @State private var selectedSession: ReviewSessionSummary?

    init(initialBoard: Workbench = .overview) {
        _board = State(initialValue: initialBoard)
    }

    private var isToday: Bool {
        life.reviewDate == HakoniwaModel.todayDateString()
    }

    var body: some View {
        Group {
            if !life.owner {
                VStack(spacing: 12) {
                    Spacer()
                    Text("解锁后查看足迹地图、日页与节律复盘。").hkFont(15).foregroundStyle(palette.inkMuted)
                    SpaceActionPill(label: "解锁箱庭", style: .primary) {
                        Task { await life.loginWithPasskey() }
                    }
                    Spacer()
                }
            } else {
                ScrollView(showsIndicators: false) {
                    VStack(alignment: .leading, spacing: 20) {
                        if let err = life.spaceErrors[.review] {
                            SpaceStatusBanner(message: err) {
                                Task { await life.loadReviewSuite(date: life.reviewDate, footprintDays: footprintSpan) }
                            }
                        }

                        switch board {
                        case .overview:
                            overviewContent
                        case .footprints:
                            footprintsContent
                        case .rhythm:
                            rhythmContent
                        case .audio:
                            audioSessionsContent
                        }
                    }
                    .padding(.horizontal, 18)
                    .padding(.top, 8)
                    .padding(.bottom, 30)
                }
                .hkScrollEdgeSoft(.top)
                .hkTopSafeAreaBar {
                    VStack(spacing: 0) {
                        dateHeaderBar
                        SpaceSegmentedControl(items: Workbench.allCases, selection: $board) { $0.title }
                            .padding(.horizontal, 18)
                            .padding(.bottom, 8)
                    }
                }
                .refreshable {
                    await life.loadReviewSuite(date: life.reviewDate, footprintDays: footprintSpan)
                }
            }
        }
        .background { MusePageBackdrop() }
        .navigationTitle("足迹与复盘")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button {
                    HibiHaptics.light()
                    pickedDate = Self.parseDate(life.reviewDate) ?? Date()
                    showDatePicker = true
                } label: {
                    Image(systemName: "calendar")
                }
                .accessibilityLabel("选择日期")
            }
        }
        .task {
            await life.loadSpace(.review)
        }
        .sheet(isPresented: $showDatePicker) {
            NavigationStack {
                VStack {
                    DatePicker(
                        "选择要回看的日期",
                        selection: $pickedDate,
                        in: ...Date(),
                        displayedComponents: .date
                    )
                    .datePickerStyle(.graphical)
                    .padding()
                    Spacer()
                }
                .background(palette.canvas.ignoresSafeArea())
                .navigationTitle("跳到某一天")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("取消") { showDatePicker = false }
                    }
                    ToolbarItem(placement: .confirmationAction) {
                        Button("查看") {
                            let target = HakoniwaModel.todayDateString(from: pickedDate)
                            showDatePicker = false
                            Task { await life.loadReviewSuite(date: target, footprintDays: footprintSpan) }
                        }
                    }
                }
            }
            .preferredColorScheme(palette.preferredColorScheme)
            .tint(palette.accent)
        }
        .sheet(item: $selectedSession) { sess in
            ReviewSessionDetailSheet(summary: sess)
                .environment(life)
                .environment(\.hkPalette, palette)
        }
    }

    // MARK: - 日期切换头 + 14 天速览点

    private var dateHeaderBar: some View {
        VStack(spacing: 8) {
            HStack(spacing: 12) {
                Button {
                    Task { await life.shiftReviewDate(byDays: -1, footprintDays: footprintSpan) }
                } label: {
                    Image(systemName: "chevron.left")
                        .hkFont(14, .semibold)
                        .foregroundStyle(palette.inkPrimary)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("前一天")

                Spacer()

                Button {
                    pickedDate = Self.parseDate(life.reviewDate) ?? Date()
                    showDatePicker = true
                } label: {
                    VStack(spacing: 2) {
                        Text(life.reviewDate)
                            .hkFont(22, .bold, mono: true)
                            .kerning(-0.5)
                            .foregroundStyle(palette.inkPrimary)
                        let sub = [
                            life.dayPage?.page?.weekday ?? life.dailyReview?.weekday,
                            life.dayPage?.frozen == true ? "已定稿日页" : "实时汇总",
                        ].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
                        if !sub.isEmpty {
                            Text(sub)
                                .hkFont(12)
                                .foregroundStyle(palette.inkMuted)
                        }
                    }
                }
                .buttonStyle(.plain)

                Spacer()

                Button {
                    Task { await life.shiftReviewDate(byDays: 1, footprintDays: footprintSpan) }
                } label: {
                    Image(systemName: "chevron.right")
                        .hkFont(14, .semibold)
                        .foregroundStyle(isToday ? palette.inkMuted.opacity(0.3) : palette.inkPrimary)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(isToday)
                .accessibilityLabel("后一天")
            }
            .padding(.horizontal, 16)

            if let ribbon = life.dailyReview?.ribbon14d, !ribbon.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(ribbon) { day in
                            let selected = day.date == life.reviewDate
                            Button {
                                Task { await life.loadReviewSuite(date: day.date, footprintDays: footprintSpan) }
                            } label: {
                                VStack(spacing: 3) {
                                    Text(day.label)
                                        .hkFont(11.5, selected ? .bold : .regular, mono: true)
                                        .foregroundStyle(selected ? palette.inkButtonText : palette.inkSecondary)
                                    Circle()
                                        .fill(day.hasSignal ? (selected ? palette.inkButtonText : palette.mint) : Color.clear)
                                        .frame(width: 4, height: 4)
                                }
                                .frame(minWidth: 38, minHeight: 44)
                                .background(selected ? palette.inkButtonFill : palette.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(.horizontal, 18)
                }
            }
        }
        .padding(.bottom, 6)
    }

    // MARK: - 1. 完整日页 + 24h 时间块账本

    @ViewBuilder
    private var overviewContent: some View {
        if life.spaceLoading.contains(.review) && life.dayPage == nil && life.dailyReview == nil {
            ProgressView().tint(palette.inkMuted).frame(maxWidth: .infinity, minHeight: 160)
        } else {
            if let page = life.dayPage?.page {
                HStack(spacing: 12) {
                    SpaceMetricBlock(label: "说过的话", value: "\(page.words.count)")
                    SpaceMetricBlock(label: "到访地点", value: "\(page.places.count)")
                    SpaceMetricBlock(label: "听歌次数", value: page.music.map { "\($0.plays)" } ?? "—")
                }

                // 屏幕与照片速览
                if page.screens != nil || (page.photos?.count ?? 0) > 0 {
                    HStack(spacing: 12) {
                        if let mac = page.screens?.computerMinutes {
                            SpaceMetricBlock(label: "电脑亮屏", value: formatMins(mac))
                        }
                        if let phone = page.screens?.phoneMinutes {
                            SpaceMetricBlock(label: "手机亮屏", value: formatMins(phone))
                        }
                        if let photos = page.photos, photos.count > 0 {
                            SpaceMetricBlock(label: "拍的照片", value: "\(photos.count) 张")
                        }
                    }
                }
            }

            // 24h 连续时间块账本 (/api/space/review/daily)
            if let blocks = life.dailyReview?.dayBlocks, !blocks.isEmpty {
                SpaceThinRule()
                VStack(alignment: .leading, spacing: 12) {
                    SpaceSectionTitle(title: "24 小时时间块", count: blocks.count)
                    ForEach(blocks) { blk in
                        HStack(alignment: .top, spacing: 10) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("\(blk.startTime)–\(blk.endTime)")
                                    .hkFont(12, .semibold, mono: true)
                                    .foregroundStyle(palette.inkSecondary)
                                if !blk.durationLabel.isEmpty {
                                    Text(blk.durationLabel)
                                        .hkFont(11, .regular, mono: true)
                                        .foregroundStyle(palette.inkMuted)
                                }
                            }
                            .frame(width: 84, alignment: .leading)

                            RoundedRectangle(cornerRadius: 2)
                                .fill(blockAccent(blk.kind))
                                .frame(width: 3, height: 34)

                            VStack(alignment: .leading, spacing: 2) {
                                Text(blk.title)
                                    .hkFont(14.5, .medium)
                                    .foregroundStyle(palette.inkPrimary)
                                if !blk.sub.isEmpty {
                                    Text(blk.sub)
                                        .hkFont(12.5)
                                        .foregroundStyle(palette.inkMuted)
                                }
                            }
                            Spacer(minLength: 0)
                        }
                    }
                }
            }

            if let page = life.dayPage?.page {
                if let techo = page.techo, !techo.chapters.isEmpty {
                    SpaceThinRule()
                    VStack(alignment: .leading, spacing: 14) {
                        SpaceSectionTitle(title: "那一天手账", count: techo.chapters.count)
                        if !techo.lead.isEmpty {
                            Text(techo.lead)
                                .hkFont(15.5, .semibold)
                                .foregroundStyle(palette.inkPrimary)
                        }
                        ForEach(Array(techo.chapters.enumerated()), id: \.element.id) { idx, ch in
                            if idx > 0 { SpaceThinRule() }
                            VStack(alignment: .leading, spacing: 7) {
                                HStack(spacing: 8) {
                                    if !ch.time.isEmpty {
                                        Text(ch.time)
                                            .hkFont(12.5, .semibold, mono: true)
                                            .foregroundStyle(palette.accentText)
                                    }
                                    if !ch.title.isEmpty {
                                        Text(ch.title)
                                            .hkFont(13.5, .semibold)
                                            .foregroundStyle(palette.inkSecondary)
                                    }
                                }
                                if !ch.doing.isEmpty {
                                    Text(ch.doing)
                                        .hkFont(15)
                                        .lineSpacing(3.5)
                                        .foregroundStyle(palette.inkPrimary)
                                        .textSelection(.enabled)
                                }
                                if !ch.guess.isEmpty {
                                    VStack(alignment: .leading, spacing: 4) {
                                        Text("她猜你当时在想")
                                            .hkFont(11.5, .semibold)
                                            .foregroundStyle(palette.inkMuted)
                                        Text(ch.guess)
                                            .hkFont(14)
                                            .lineSpacing(3)
                                            .foregroundStyle(palette.inkSecondary)
                                            .textSelection(.enabled)
                                        if let fb = ch.feedback, fb.verdict == "off_mark", !fb.note.isEmpty {
                                            Text("你当时真实在想：\(fb.note)")
                                                .hkFont(13.5, .medium)
                                                .foregroundStyle(palette.inkPrimary)
                                                .padding(.top, 2)
                                        }
                                    }
                                    .padding(.leading, 10)
                                    .overlay(alignment: .leading) {
                                        RoundedRectangle(cornerRadius: 1)
                                            .fill(palette.accentText.opacity(0.65))
                                            .frame(width: 2)
                                    }
                                }
                            }
                        }
                        if !techo.overallGuess.isEmpty {
                            SpaceThinRule()
                            Text(techo.overallGuess)
                                .hkFont(14.5)
                                .lineSpacing(3.5)
                                .foregroundStyle(palette.inkSecondary)
                        }
                    }
                }

                let shownJournals = (page.techo?.chapters.isEmpty == false)
                    ? page.journal.filter { $0.source != "talk" }
                    : page.journal
                if !shownJournals.isEmpty {
                    SpaceThinRule()
                    VStack(alignment: .leading, spacing: 12) {
                        SpaceSectionTitle(title: "日记", count: shownJournals.count)
                        ForEach(Array(shownJournals.enumerated()), id: \.element.id) { idx, entry in
                            if idx > 0 { SpaceThinRule() }
                            VStack(alignment: .leading, spacing: 5) {
                                if let mood = entry.mood, !mood.isEmpty {
                                    Text(mood).hkFont(12.5, .semibold).foregroundStyle(palette.accentText)
                                }
                                Text(entry.body)
                                    .hkFont(15.5)
                                    .lineSpacing(4)
                                    .foregroundStyle(palette.inkPrimary)
                                    .textSelection(.enabled)
                            }
                        }
                    }
                }

                if !page.made.isEmpty {
                    SpaceThinRule()
                    VStack(alignment: .leading, spacing: 10) {
                        SpaceSectionTitle(title: "那天做成的事", count: page.made.count)
                        ForEach(page.made) { m in
                            HStack(spacing: 8) {
                                Text(m.project)
                                    .hkFont(12, .semibold)
                                    .foregroundStyle(palette.inkMuted)
                                    .frame(width: 68, alignment: .leading)
                                Text(m.title)
                                    .hkFont(14.5, .medium)
                                    .foregroundStyle(palette.inkPrimary)
                                Spacer()
                            }
                        }
                    }
                }

                if !page.events.isEmpty || !page.people.isEmpty {
                    SpaceThinRule()
                    VStack(alignment: .leading, spacing: 10) {
                        SpaceSectionTitle(title: "经历与见面", count: page.events.count + page.people.count)
                        ForEach(page.events) { ev in
                            VStack(alignment: .leading, spacing: 2) {
                                Text(ev.title).hkFont(14.5, .semibold).foregroundStyle(palette.inkPrimary)
                                if !ev.detail.isEmpty {
                                    Text(ev.detail).hkFont(13.5).foregroundStyle(palette.inkSecondary)
                                }
                            }
                        }
                        ForEach(page.people) { p in
                            Text("\(p.name)：\(p.summary)").hkFont(14).foregroundStyle(palette.inkSecondary)
                        }
                    }
                }

                if let money = page.money, !money.items.isEmpty {
                    SpaceThinRule()
                    VStack(alignment: .leading, spacing: 8) {
                        SpaceSectionTitle(title: "当天个人花销", count: money.items.count)
                        ForEach(money.items.prefix(8)) { tx in
                            HStack {
                                Text(tx.merchant).hkFont(14, .medium).foregroundStyle(palette.inkPrimary).lineLimit(1)
                                Spacer()
                                Text(SpaceMoneyFormat.format(tx.amount, currency: tx.currency))
                                    .hkFont(14, .semibold, mono: true)
                                    .foregroundStyle(palette.inkPrimary)
                            }
                        }
                    }
                }

                if !page.words.isEmpty {
                    SpaceThinRule()
                    VStack(alignment: .leading, spacing: 10) {
                        SpaceSectionTitle(title: "那天说过的话", count: page.words.count)
                        ForEach(Array(page.words.prefix(25).enumerated()), id: \.element.id) { idx, w in
                            if idx > 0 { SpaceThinRule() }
                            VStack(alignment: .leading, spacing: 3) {
                                Text([w.at, w.wherePlace].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · "))
                                    .hkFont(12, .medium, mono: true)
                                    .foregroundStyle(palette.inkMuted)
                                Text(w.text).hkFont(14.5).foregroundStyle(palette.inkPrimary).textSelection(.enabled)
                            }
                        }
                    }
                }

                if let music = page.music, !music.top.isEmpty {
                    SpaceThinRule()
                    VStack(alignment: .leading, spacing: 10) {
                        SpaceSectionTitle(title: "那天听的歌", count: music.plays)
                        ForEach(music.top.prefix(8)) { track in
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(track.title).hkFont(14.5, .medium).foregroundStyle(palette.inkPrimary).lineLimit(1)
                                    if !track.artist.isEmpty {
                                        Text(track.artist).hkFont(12.5).foregroundStyle(palette.inkMuted).lineLimit(1)
                                    }
                                }
                                Spacer()
                                Text("\(track.times) 次")
                                    .hkFont(13, .semibold, mono: true)
                                    .foregroundStyle(palette.inkMuted)
                            }
                        }
                    }
                }

                if let decided = page.decided, !decided.decisions.isEmpty {
                    SpaceThinRule()
                    VStack(alignment: .leading, spacing: 8) {
                        SpaceSectionTitle(title: "那天拍板的事", count: decided.decisions.count)
                        ForEach(decided.decisions) { d in
                            Text("· [\(d.project)] \(d.text)")
                                .hkFont(13.5)
                                .foregroundStyle(palette.inkSecondary)
                        }
                    }
                }

                if !page.unavailable.isEmpty {
                    SpaceThinRule()
                    VStack(alignment: .leading, spacing: 5) {
                        SpaceSectionTitle(title: "当时没取到的部分")
                        ForEach(page.unavailable.sorted(by: { $0.key < $1.key }), id: \.key) { k, v in
                            Text("· \(k)：\(v)").hkFont(12.5).foregroundStyle(palette.inkMuted)
                        }
                    }
                }
            } else {
                Text("这一天还没有可读的日页记录。").hkFont(14.5).foregroundStyle(palette.inkMuted)
            }
        }
    }

    // MARK: - 2. 原生 MapKit 足迹地图

    @ViewBuilder
    private var footprintsContent: some View {
        HStack(spacing: 8) {
            ForEach([1, 7, 14], id: \.self) { span in
                SpaceActionPill(label: span == 1 ? "当天" : "近 \(span) 天", style: footprintSpan == span ? .recommended : .secondary) {
                    footprintSpan = span
                    Task { await life.loadReviewFootprints(date: life.reviewDate, days: span) }
                }
            }
            Spacer()
            if footprintSpan > 1, let ov = life.footprintsReview?.overlay {
                let trailsM = ov.trails.reduce(0.0) { $0 + $1.distanceM }
                let spanText = !ov.totalDistance14dDisplay.isEmpty && footprintSpan == 14
                    ? "\(ov.totalDistance14dDisplay) · \(ov.trails.count) 天"
                    : (trailsM > 0 ? String(format: "%.1f km · %d 天", trailsM / 1000.0, ov.trails.count) : (life.footprintsReview?.selectedDay?.distanceDisplay ?? "0 km"))
                Text(spanText)
                    .hkFont(13.5, .bold, mono: true)
                    .foregroundStyle(palette.inkPrimary)
            } else if let dist = life.footprintsReview?.selectedDay?.distanceDisplay {
                Text(dist)
                    .hkFont(14, .bold, mono: true)
                    .foregroundStyle(palette.inkPrimary)
            }
        }

        if let day = life.footprintsReview?.selectedDay {
            let stopCoords: [(FootprintStop, CLLocationCoordinate2D)] = day.stops.compactMap { s in
                guard let lat = s.lat, let lon = s.lon else { return nil }
                return (s, CLLocationCoordinate2D(latitude: lat, longitude: lon))
            }
            let segmentPolylines: [(String, [CLLocationCoordinate2D])] = day.segments.compactMap { seg in
                let pts = seg.points.compactMap { arr -> CLLocationCoordinate2D? in
                    guard arr.count >= 2 else { return nil }
                    return CLLocationCoordinate2D(latitude: arr[0], longitude: arr[1])
                }
                return pts.count >= 2 ? (seg.mode, pts) : nil
            }
            let overlayPolylines: [(String, [CLLocationCoordinate2D])] = footprintSpan > 1
                ? (life.footprintsReview?.overlay?.trails ?? []).compactMap { tr in
                    let pts = tr.points.compactMap { arr -> CLLocationCoordinate2D? in
                        guard arr.count >= 2 else { return nil }
                        return CLLocationCoordinate2D(latitude: arr[0], longitude: arr[1])
                    }
                    return pts.count >= 2 ? (tr.date, pts) : nil
                }
                : []
            let fallbackLine: [CLLocationCoordinate2D] = day.rawPoints.compactMap { arr in
                guard arr.count >= 2 else { return nil }
                return CLLocationCoordinate2D(latitude: arr[0], longitude: arr[1])
            }

            if !stopCoords.isEmpty || !segmentPolylines.isEmpty || !overlayPolylines.isEmpty || fallbackLine.count >= 2 {
                Map {
                    ForEach(Array(overlayPolylines.enumerated()), id: \.offset) { _, pair in
                        MapPolyline(coordinates: pair.1)
                            .stroke(palette.inkSecondary.opacity(0.45), lineWidth: 2.5)
                    }
                    ForEach(Array(segmentPolylines.enumerated()), id: \.offset) { _, pair in
                        MapPolyline(coordinates: pair.1)
                            .stroke(pair.0 == "walking" || pair.0 == "walk" ? palette.mint : palette.accent, lineWidth: 4)
                    }
                    if segmentPolylines.isEmpty && fallbackLine.count >= 2 {
                        MapPolyline(coordinates: fallbackLine)
                            .stroke(palette.mint, lineWidth: 4)
                    }
                    ForEach(stopCoords, id: \.0.id) { stop, coord in
                        Marker(stop.name, coordinate: coord)
                            .tint(palette.accent)
                    }
                }
                .mapStyle(.standard(elevation: .flat))
                .frame(height: 280)
                .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
            } else {
                Text("这一天没有记录到 GPS 轨迹点。")
                    .hkFont(14.5)
                    .foregroundStyle(palette.inkMuted)
                    .padding(.vertical, 12)
            }

            if !day.stops.isEmpty {
                SpaceThinRule()
                VStack(alignment: .leading, spacing: 12) {
                    SpaceSectionTitle(title: "停留地点", count: day.stops.count)
                    ForEach(Array(day.stops.enumerated()), id: \.element.id) { idx, stop in
                        if idx > 0 { SpaceThinRule() }
                        HStack(alignment: .firstTextBaseline, spacing: 10) {
                            Text(stop.departed.isEmpty ? stop.arrived : "\(stop.arrived)–\(stop.departed)")
                                .hkFont(13, .semibold, mono: true)
                                .foregroundStyle(palette.inkSecondary)
                                .frame(width: 92, alignment: .leading)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(stop.name).hkFont(15, .medium).foregroundStyle(palette.inkPrimary)
                                let meta = [stop.area, stop.durationLabel].filter { !$0.isEmpty }.joined(separator: " · ")
                                if !meta.isEmpty {
                                    Text(meta).hkFont(12.5).foregroundStyle(palette.inkMuted)
                                }
                            }
                            Spacer()
                        }
                    }
                }
            }
        } else {
            Text("足迹数据暂不可用。").hkFont(14.5).foregroundStyle(palette.inkMuted)
        }
    }

    // MARK: - 3. 身心节律与 Swift Charts 趋势

    @ViewBuilder
    private var rhythmContent: some View {
        if let rh = life.rhythmReview {
            if let sel = rh.selectedDay {
                if !sel.nijikaNote.isEmpty {
                    Text(sel.nijikaNote)
                        .hkFont(15, .medium)
                        .foregroundStyle(palette.inkPrimary)
                }

                // 三环状态（专注 / 睡眠 / 步数）
                if let rings = sel.rings {
                    HStack(spacing: 12) {
                        if let f = rings.focus { ringCard(f, color: palette.accent) }
                        if let s = rings.sleep { ringCard(s, color: palette.mint) }
                        if let w = rings.walk { ringCard(w, color: palette.inkPrimary) }
                    }
                }

                if !sel.vitals.isEmpty {
                    SpaceThinRule()
                    VStack(alignment: .leading, spacing: 10) {
                        SpaceSectionTitle(title: "当天体征")
                        LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 10) {
                            ForEach(sel.vitals) { v in
                                VStack(alignment: .leading, spacing: 3) {
                                    Text(v.label).hkFont(12).foregroundStyle(palette.inkMuted)
                                    Text(v.value).hkFont(18, .bold, mono: true).foregroundStyle(palette.inkPrimary)
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(12)
                                .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                            }
                        }
                    }
                }
            }

            // 14 天步数与睡眠趋势图
            let sleepPts = rh.series.compactMap { pt -> (String, Double)? in
                guard let v = pt.sleepHours else { return nil }
                return (pt.label, v)
            }
            let hasAnyRhythm = rh.selectedDay != nil || !sleepPts.isEmpty || !rh.series.compactMap(\.steps).isEmpty
            if !hasAnyRhythm {
                Text("这一天还没有记录到身心节律数据。")
                    .hkFont(14.5)
                    .foregroundStyle(palette.inkMuted)
                    .padding(.vertical, 16)
            }
            if !sleepPts.isEmpty {
                SpaceThinRule()
                RhythmScrubChart(
                    title: "近 14 天睡眠（小时）",
                    points: sleepPts,
                    color: palette.mint,
                    isBar: true,
                    formatValue: { String(format: "%.1f 小时", $0) }
                )
            }

            let stepPts = rh.series.compactMap { pt -> (String, Double)? in
                guard let v = pt.steps else { return nil }
                return (pt.label, v)
            }
            if !stepPts.isEmpty {
                SpaceThinRule()
                RhythmScrubChart(
                    title: "近 14 天步数",
                    points: stepPts,
                    color: palette.accent,
                    isBar: false,
                    formatValue: { "\(Int($0).formatted()) 步" }
                )
            }
        } else {
            Text("身心节律数据暂不可用。").hkFont(14.5).foregroundStyle(palette.inkMuted)
        }
    }

    private func ringCard(_ ring: RhythmRing, color: Color) -> some View {
        VStack(spacing: 8) {
            ZStack {
                Circle()
                    .stroke(palette.divider, lineWidth: 6)
                Circle()
                    .trim(from: 0, to: CGFloat(min(100, max(0, ring.pct))) / 100.0)
                    .stroke(color, style: StrokeStyle(lineWidth: 6, lineCap: .round))
                    .rotationEffect(.degrees(-90))
                Text(ring.measured ? "\(ring.pct)%" : "—")
                    .hkFont(13, .bold, mono: true)
                    .foregroundStyle(palette.inkPrimary)
            }
            .frame(width: 56, height: 56)
            Text(ring.label).hkFont(12, .medium).foregroundStyle(palette.inkMuted)
            Text(ring.valueDisplay).hkFont(13.5, .semibold, mono: true).foregroundStyle(palette.inkPrimary)
        }
        .frame(maxWidth: .infinity)
        .padding(.vertical, 12)
        .background(palette.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    // MARK: - 4. 录音场次列表

    @ViewBuilder
    private var audioSessionsContent: some View {
        if let sessResp = life.reviewSessions {
            if sessResp.voicesPending > 0 {
                Text("还有 \(sessResp.voicesPending) 个未认领声纹，可在电脑端或试听后认人。")
                    .hkFont(13)
                    .foregroundStyle(palette.accentText)
            }
            if sessResp.sessions.isEmpty {
                Text("这一天还没有整理好的录音对话场次。")
                    .hkFont(14.5)
                    .foregroundStyle(palette.inkMuted)
                    .padding(.vertical, 12)
            } else {
                ForEach(Array(sessResp.sessions.enumerated()), id: \.element.id) { idx, s in
                    if idx > 0 { SpaceThinRule() }
                    Button {
                        selectedSession = s
                    } label: {
                        HStack(alignment: .top, spacing: 10) {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(s.title)
                                    .hkFont(15.5, .semibold)
                                    .foregroundStyle(palette.inkPrimary)
                                let meta = ["\(s.startTime)–\(s.endTime)", s.durationMinutes > 0 ? "\(s.durationMinutes) 分钟" : nil, s.placeLabel.isEmpty ? nil : s.placeLabel]
                                    .compactMap { $0 }.joined(separator: " · ")
                                Text(meta)
                                    .hkFont(12.5, .regular, mono: true)
                                    .foregroundStyle(palette.inkMuted)
                                if !s.summary.isEmpty {
                                    Text(s.summary)
                                        .hkFont(13.5)
                                        .foregroundStyle(palette.inkSecondary)
                                        .lineLimit(2)
                                }
                            }
                            Spacer()
                            Image(systemName: "chevron.right")
                                .hkFont(12, .semibold)
                                .foregroundStyle(palette.inkMuted)
                                .padding(.top, 4)
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
        } else {
            Text("录音复盘数据暂不可用。").hkFont(14.5).foregroundStyle(palette.inkMuted)
        }
    }

    private func blockAccent(_ kind: String) -> Color {
        switch kind {
        case "mac_deep": palette.mint
        case "place", "transit": palette.accent
        case "sleep": palette.inkMuted.opacity(0.45)
        default: palette.inkSecondary.opacity(0.6)
        }
    }

    private func formatMins(_ mins: Int) -> String {
        mins >= 60 ? "\(mins / 60)h \(mins % 60)m" : "\(mins)m"
    }

    private static func parseDate(_ s: String) -> Date? {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd"
        return f.date(from: s)
    }
}

private struct RhythmScrubChart: View {
    @Environment(\.hkPalette) private var palette
    let title: String
    let points: [(String, Double)]
    let color: Color
    let isBar: Bool
    let formatValue: (Double) -> String

    @State private var selectedLabel: String?

    private var activePoint: (String, Double)? {
        guard let selectedLabel else { return nil }
        return points.first { $0.0 == selectedLabel }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline) {
                SpaceSectionTitle(title: title)
                Spacer(minLength: 8)
                if let pt = activePoint {
                    Text("\(pt.0) · \(formatValue(pt.1))")
                        .hkFont(13, .semibold, mono: true)
                        .foregroundStyle(palette.inkPrimary)
                } else {
                    Text("按住滑动读数")
                        .hkFont(11.5)
                        .foregroundStyle(palette.inkMuted)
                }
            }

            Chart {
                ForEach(Array(points.enumerated()), id: \.offset) { _, pt in
                    if isBar {
                        BarMark(x: .value("日期", pt.0), y: .value("数值", pt.1))
                            .foregroundStyle(selectedLabel == nil || selectedLabel == pt.0 ? color : color.opacity(0.38))
                            .cornerRadius(4)
                    } else {
                        LineMark(x: .value("日期", pt.0), y: .value("数值", pt.1))
                            .interpolationMethod(.catmullRom)
                            .foregroundStyle(color)
                            .lineStyle(StrokeStyle(lineWidth: 2))
                        PointMark(x: .value("日期", pt.0), y: .value("数值", pt.1))
                            .symbolSize(selectedLabel == pt.0 ? 54 : 22)
                            .foregroundStyle(color)
                    }
                }
                if let pt = activePoint {
                    RuleMark(x: .value("日期", pt.0))
                        .lineStyle(StrokeStyle(lineWidth: 1, dash: [3, 3]))
                        .foregroundStyle(palette.inkMuted)
                }
            }
            .chartXSelection(value: $selectedLabel)
            .frame(height: 128)
            .onChange(of: selectedLabel) { _, next in
                if next != nil { HibiHaptics.selection() }
            }
        }
    }
}

private struct ReviewSessionDetailSheet: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss
    let summary: ReviewSessionSummary

    @State private var detail: ReviewSessionDetail?
    @State private var loading = true
    @State private var loadError: String?
    @State private var playingTurnID: String?
    @State private var loadingTurnID: String?
    @State private var clipError: String?
    @State private var audioPlayer: AVAudioPlayer?

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    Text(detail?.title ?? summary.title)
                        .hkFont(19, .bold)
                        .foregroundStyle(palette.inkPrimary)
                    if let s = detail?.summary, !s.isEmpty {
                        Text(s)
                            .hkFont(14.5)
                            .lineSpacing(3)
                            .foregroundStyle(palette.inkSecondary)
                    }
                    if let clipError {
                        Text(clipError)
                            .hkFont(13)
                            .foregroundStyle(palette.coral)
                    }
                    SpaceThinRule()
                    if loading {
                        ProgressView().tint(palette.inkMuted).frame(maxWidth: .infinity, minHeight: 100)
                    } else if let loadError {
                        SpaceStatusBanner(message: loadError) {
                            Task { await loadDetail() }
                        }
                    } else if let turns = detail?.turns, !turns.isEmpty {
                        ForEach(turns) { t in
                            turnRow(t)
                        }
                    } else {
                        Text("这场录音还没有逐句转写。")
                            .hkFont(14)
                            .foregroundStyle(palette.inkMuted)
                    }
                }
                .padding(18)
            }
            .background(palette.canvas.ignoresSafeArea())
            .navigationTitle("录音详情")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("关闭") {
                        stopPlayback()
                        dismiss()
                    }
                }
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .tint(palette.accent)
        .task {
            await loadDetail()
        }
        .onDisappear {
            stopPlayback()
        }
    }

    private func loadDetail() async {
        loading = true
        loadError = nil
        do {
            detail = try await life.fetchReviewSessionDetail(id: summary.id)
        } catch {
            loadError = "读取录音详情失败：\(error.localizedDescription)"
        }
        loading = false
    }

    private func turnRow(_ t: ReviewSessionTurn) -> some View {
        let isPlaying = (playingTurnID == t.id)
        let isLoadingClip = (loadingTurnID == t.id)
        return VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 8) {
                Text([t.speaker, t.time].filter { !$0.isEmpty }.joined(separator: " · "))
                    .hkFont(12, .semibold, mono: true)
                    .foregroundStyle(isPlaying ? palette.accentText : palette.inkMuted)
                Spacer()
                if t.canPlayAudio {
                    Button {
                        toggleClip(for: t)
                    } label: {
                        HStack(spacing: 4) {
                            if isLoadingClip {
                                ProgressView()
                                    .controlSize(.mini)
                                    .tint(palette.inkSecondary)
                            } else {
                                Image(systemName: isPlaying ? "stop.fill" : "play.fill")
                                    .font(.system(size: 10, weight: .bold))
                            }
                            Text(isPlaying ? "停止" : "原声")
                                .hkFont(11.5, .semibold)
                        }
                        .foregroundStyle(isPlaying ? palette.accentInk : palette.inkSecondary)
                        .padding(.horizontal, 9)
                        .padding(.vertical, 4)
                        .background(isPlaying ? palette.accent : palette.surface, in: Capsule())
                    }
                    .buttonStyle(HakoniwaPressStyle())
                }
            }
            Text(t.text)
                .hkFont(15)
                .lineSpacing(3)
                .foregroundStyle(palette.inkPrimary)
                .textSelection(.enabled)
        }
        .padding(.vertical, 6)
        .padding(.horizontal, isPlaying ? 10 : 0)
        .background(
            isPlaying
                ? palette.surface.opacity(0.85)
                : Color.clear,
            in: RoundedRectangle(cornerRadius: 12, style: .continuous)
        )
    }

    private func toggleClip(for turn: ReviewSessionTurn) {
        HibiHaptics.light()
        if playingTurnID == turn.id {
            stopPlayback()
            return
        }
        guard let seq = turn.sentenceFrom, !turn.chunkId.isEmpty else { return }
        stopPlayback()
        clipError = nil
        loadingTurnID = turn.id
        let encChunk = turn.chunkId.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? turn.chunkId
        Task {
            do {
                let wav = try await life.fetchData("api/space/review/voices/clip?chunk=\(encChunk)&seq=\(seq)")
                guard loadingTurnID == turn.id else { return }
                try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .spokenAudio, options: [.duckOthers])
                try? AVAudioSession.sharedInstance().setActive(true)
                let player = try AVAudioPlayer(data: wav)
                player.prepareToPlay()
                player.play()
                audioPlayer = player
                loadingTurnID = nil
                playingTurnID = turn.id
                let dur = max(0.3, player.duration)
                try? await Task.sleep(for: .seconds(dur + 0.1))
                if playingTurnID == turn.id, audioPlayer?.isPlaying != true {
                    playingTurnID = nil
                }
            } catch {
                if loadingTurnID == turn.id {
                    loadingTurnID = nil
                    clipError = "这段原声暂时没取到（可能已归档或尚未切分）"
                }
            }
        }
    }

    private func stopPlayback() {
        audioPlayer?.stop()
        audioPlayer = nil
        playingTurnID = nil
        loadingTurnID = nil
    }
}
