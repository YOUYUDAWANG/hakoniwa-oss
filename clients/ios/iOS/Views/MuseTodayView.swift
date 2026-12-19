import SwiftUI

/// 箱庭「今天」统一主页（采用 Muse 视觉语言：开放画布、嵌入式红顶日历卡、安静纸条拍板、绿点方框勾选约定与专注）。
struct MuseTodayView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @ObservedObject private var adhd = ADHDSessionStore.shared

    var onOpenCalendar: () -> Void

    @State private var busyIDs: Set<String> = []
    @State private var selectedDecision: DecisionEntry?
    @State private var showAllDecisions = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private let calRed = Color(red: 0xC2 / 255.0, green: 0x27 / 255.0, blue: 0x23 / 255.0)

    private var todayTitle: String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "zh_CN")
        f.dateFormat = "M月d日 EEE"
        return f.string(from: Date())
    }

    private var pendingDecisions: [DecisionEntry] {
        var list: [DecisionEntry] = []
        list.append(contentsOf: life.actionableButlerItems.map(DecisionEntry.butler))
        list.append(contentsOf: life.actionableAskCards.map(DecisionEntry.ask))
        list.append(contentsOf: life.actionableDrafts.map(DecisionEntry.draft))
        list.append(contentsOf: life.actionablePortraits.map(DecisionEntry.portrait))
        if life.owner {
            list.append(contentsOf: life.visibleHandoffs.map(DecisionEntry.handoff))
        }
        return list
    }

    var body: some View {
        ScrollViewReader { proxy in
        ScrollView(showsIndicators: false) {
            VStack(alignment: .leading, spacing: 0) {
                Color.clear.frame(height: 0).id("today-top")
                // 1. 今日日期大标题 + 节律小点 + 她留的一句话轻胶囊
                VStack(alignment: .leading, spacing: 14) {
                    HStack(alignment: .firstTextBaseline) {
                        Text(todayTitle)
                            .hkFont(28, .bold)
                            .kerning(-0.5)
                            .foregroundStyle(palette.inkPrimary)
                            .spaceTextHalo()
                        Spacer()
                        if !adhd.sleep7dDots.isEmpty {
                            HStack(spacing: 4.5) {
                                ForEach(adhd.sleep7dDots) { dot in
                                    sleepDotGlyph(dot.status)
                                }
                            }
                            .accessibilityElement(children: .ignore)
                            .accessibilityLabel(sleepDotsAccessibilityLabel)
                        } else if life.owner && pendingDecisions.isEmpty {
                            NavigationLink(value: StageNavRoute.space(.activity)) {
                                HStack(spacing: 3) {
                                    Text("推进记录")
                                    Image(systemName: "chevron.right")
                                        .font(.system(size: 10.5, weight: .semibold))
                                }
                                .hkFont(13, .medium)
                                .foregroundStyle(palette.inkMuted)
                            }
                            .buttonStyle(HakoniwaPressStyle())
                        }
                    }
                    if !adhd.sleep7dDots.isEmpty && life.owner && pendingDecisions.isEmpty {
                        HStack {
                            NavigationLink(value: StageNavRoute.space(.activity)) {
                                HStack(spacing: 3) {
                                    Text("推进记录")
                                    Image(systemName: "chevron.right")
                                        .font(.system(size: 10.5, weight: .semibold))
                                }
                                .hkFont(13, .medium)
                                .foregroundStyle(palette.inkMuted)
                            }
                            .buttonStyle(HakoniwaPressStyle())
                            Spacer()
                        }
                    }

                    if let note = life.visibleReasonNote {
                        Button {
                            HibiHaptics.light()
                            Task {
                                await life.askAboutSpace(.today, object: "reason", label: "今天的话", prefill: "关于你说的「\(note)」，")
                            }
                        } label: {
                            HStack(spacing: 8) {
                                Text(note)
                                    .hkFont(17, .medium)
                                    .foregroundStyle(palette.inkSecondary)
                                    .lineLimit(2)
                                    .multilineTextAlignment(.leading)
                                Spacer(minLength: 4)
                            }
                            .frame(minHeight: 44)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(HakoniwaPressStyle())
                    }
                }
                .padding(.horizontal, 18)
                .padding(.bottom, 12)

                if !life.owner {
                    lockedPrompt
                } else {
                    if let err = life.spaceErrors[.today] {
                        SpaceStatusBanner(message: err) {
                            Task { await life.loadSpace(.today, force: true) }
                        }
                        .padding(.horizontal, 18)
                        .padding(.bottom, 12)
                    }

                    // 2. 接下来日程（Muse 嵌入式红顶日历卡）
                    let schedules = life.companionPulse?.upcomingSchedule ?? []
                    if let note = life.companionPulse?.calendarNote {
                        Text(note).font(.footnote).foregroundStyle(.secondary)
                            .padding(.horizontal, 18).padding(.vertical, 6)
                    }
                    if let firstSched = schedules.first {
                        calendarPost(first: firstSched, restCount: max(0, schedules.count - 1))
                        SpaceThinRule()
                    }

                    if let pulse = life.companionPulse, !pulse.renewals.isEmpty || pulse.renewalNote != nil {
                        TodayRenewals(pulse: pulse)
                            .padding(.horizontal, 18)
                            .padding(.vertical, 12)
                        SpaceThinRule()
                    }

                    // 今日主线
                    if let compass = life.visibleLeadCompass {
                        leadPost(compass)
                        SpaceThinRule()
                    }

                    // 3. 待你拍板（安静纸条流，点开弹拍板 Sheet，不在首页堆按钮）
                    if !pendingDecisions.isEmpty {
                        decisionsSection
                        SpaceThinRule()
                    }

                    ForEach(life.visibleCuratedCards) { card in
                        curatedPost(card)
                        SpaceThinRule()
                    }

                    // 4.5 虹夏动态小组件（Mini-PageKit，与 Web 主页同源双向状态）
                    ForEach(life.deskKitWidgets) { kit in
                        MuseDeskKitView(creation: kit)
                        SpaceThinRule()
                    }

                    // 5. 专注与约定（Muse 绿点「追踪」开放勾选流）
                    trackingAndFocusSection
                }
            }
            .padding(.top, 8)
            .padding(.bottom, 16)
            .animation(reduceMotion ? nil : HakoniwaTheme.panel, value: pendingDecisions.map(\.id))
            .animation(reduceMotion ? nil : HakoniwaTheme.panel, value: life.visibleCuratedCards.map(\.id))
            .animation(reduceMotion ? nil : HakoniwaTheme.panel, value: life.actionablePromises.map(\.id))
            .animation(reduceMotion ? nil : HakoniwaTheme.panel, value: life.actionableMailTodos.map(\.id))
            .animation(reduceMotion ? nil : HakoniwaTheme.panel, value: adhd.snapshot?.active_sessions.map(\.session_id))
        }
        .hkTabBarScrollFade()
        .background {
            MusePageBackdrop()
        }
        .hkScrollEdgeSoft(.vertical)
        .refreshable {
            await life.loadSpace(.today, force: true)
            await adhd.refresh()
        }
        .task(id: life.owner) {
            guard life.owner else { return }
            await life.loadSpace(.today)
            await adhd.refresh()
        }
        .onChange(of: life.tabReselectTick) { _, _ in
            guard life.selectedTab == .today else { return }
            withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                proxy.scrollTo("today-top", anchor: .top)
            }
        }
        .onAppear {
            focusHighlightedDecisionIfNeeded(proxy: proxy)
        }
        .onChange(of: life.highlightedDecisionID) { _, _ in
            focusHighlightedDecisionIfNeeded(proxy: proxy)
        }
        .onChange(of: pendingDecisions.map(\.id)) { _, _ in
            focusHighlightedDecisionIfNeeded(proxy: proxy)
        }
        }
        .sheet(item: $selectedDecision) { entry in
            NavigationStack {
                ScrollView(showsIndicators: false) {
                    VStack(alignment: .leading, spacing: 18) {
                        DecisionEntryView(entry: entry, isLead: true) {
                            let delayMs = reduceMotion ? 100 : 240
                            Task {
                                try? await Task.sleep(for: .milliseconds(delayMs))
                                if selectedDecision?.id == entry.id {
                                    selectedDecision = nil
                                }
                            }
                        }
                    }
                    .padding(20)
                }
                .scrollDismissesKeyboard(.interactively)
                .hkKeyboardDismissToolbar()
                .background { MusePageBackdrop() }
                .navigationTitle("拍板")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .topBarTrailing) {
                        Button {
                            HibiHaptics.light()
                            selectedDecision = nil
                        } label: {
                            Image(systemName: "xmark")
                                .font(.system(size: 14, weight: .semibold))
                        }
                        .accessibilityLabel("关闭")
                    }
                }
            }
            .environment(life)
            .environment(\.hkPalette, palette)
            .preferredColorScheme(palette.preferredColorScheme)
            .presentationDetents([.medium, .large])
            .presentationDragIndicator(.visible)
        }
    }

    private var lockedPrompt: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("解锁后查看今日日程、待你拍板与专注节奏。")
                .hkFont(15)
                .foregroundStyle(palette.inkMuted)
            SpaceActionPill(label: "解锁箱庭", style: .recommended) {
                Task { await life.loginWithPasskey() }
            }
        }
        .padding(.horizontal, 18)
        .padding(.top, 20)
    }

    // MARK: - 嵌入式红顶日历卡

    private func calendarPost(first: ScheduleBrief, restCount: Int) -> some View {
        let calParts = calendarIconParts(from: first.startAt)
        let timeLabel = first.allDay ? "全天" : calParts?.time ?? first.startAt

        return HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 10) {
                Button {
                    HibiHaptics.light()
                    onOpenCalendar()
                } label: {
                    HStack(alignment: .center, spacing: 14) {
                        if let calParts {
                            VStack(spacing: 0) {
                                Text(calParts.month)
                                    .hkFont(11, .bold, maxScale: 1.3)
                                    .foregroundStyle(.white)
                                    .frame(maxWidth: .infinity)
                                    .padding(.vertical, 3.5)
                                    .background(calRed)
                                VStack(spacing: 1) {
                                    Text(calParts.day)
                                        .hkFont(22, .bold, mono: true, maxScale: 1.3)
                                        .foregroundStyle(palette.inkPrimary)
                                    Text(calParts.weekday)
                                        .hkFont(11, .medium, maxScale: 1.3)
                                        .foregroundStyle(palette.inkMuted)
                                }
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 5)
                                .background(palette.surface)
                            }
                            .frame(width: 58)
                            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                            .overlay(
                                RoundedRectangle(cornerRadius: 8, style: .continuous)
                                    .strokeBorder(palette.divider, lineWidth: 0.8)
                            )
                        }

                        VStack(alignment: .leading, spacing: 4) {
                            Text(first.title)
                                .hkFont(15.5, .semibold)
                                .foregroundStyle(palette.inkPrimary)
                                .lineLimit(2)
                            if let loc = first.location, !loc.isEmpty {
                                Text(loc)
                                    .hkFont(13)
                                    .foregroundStyle(palette.inkMuted)
                                    .lineLimit(1)
                            }
                            Text(timeLabel)
                                .hkFont(15, .semibold, mono: true)
                                .foregroundStyle(palette.isLight ? calRed : palette.coral)
                        }
                        Spacer(minLength: 0)
                    }
                    .padding(12)
                    .background(palette.surface, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 20, style: .continuous)
                            .strokeBorder(palette.divider, lineWidth: 0.75)
                    )
                }
                .buttonStyle(HakoniwaPressStyle())

                microActionBar(
                    id: "sched:\(first.id)",
                    primaryLabel: nil,
                    primaryIcon: "calendar",
                    trailingTime: restCount > 0 ? "之后还有 \(restCount) 项" : "",
                    onDiscuss: {
                        Task { await life.askAboutSpace(.today, object: first.id, label: first.title, prefill: "关于「\(first.title)」这个安排，") }
                    },
                    onPrimary: onOpenCalendar
                )
            }
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 16)
    }

    // MARK: - 待你拍板（极简纸条流）

    private var decisionsSection: some View {
        let visible = showAllDecisions ? pendingDecisions : Array(pendingDecisions.prefix(3))
        return VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("待你拍板")
                    .hkFont(15, .semibold)
                    .foregroundStyle(palette.inkMuted)
                Spacer()
                NavigationLink(value: StageNavRoute.space(.activity)) {
                    HStack(spacing: 3) {
                        Text("\(pendingDecisions.count) 项 · 查看动态")
                            .hkFont(12.5, .medium, mono: true)
                        Image(systemName: "chevron.right")
                            .font(.system(size: 10.5, weight: .semibold))
                    }
                    .foregroundStyle(palette.inkMuted)
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 18)
            .padding(.top, 16)
            .padding(.bottom, 6)

            ForEach(Array(visible.enumerated()), id: \.element.id) { idx, entry in
                let isHighlighted = (life.highlightedDecisionID == entry.id)
                if idx > 0 { SpaceThinRule().padding(.leading, 66) }
                Button {
                    HibiHaptics.light()
                    if isHighlighted {
                        life.highlightedDecisionID = nil
                    }
                    selectedDecision = entry
                } label: {
                    HStack(alignment: .top, spacing: 14) {
                        MuseFeedGlyph(symbol: symbolFor(entry), tint: tintFor(entry))
                            .padding(.top, 2)
                        VStack(alignment: .leading, spacing: 4) {
                            Text(titleFor(entry))
                                .hkFont(15.5, .bold)
                                .foregroundStyle(palette.inkPrimary)
                                .multilineTextAlignment(.leading)
                                .lineLimit(2)
                                .fixedSize(horizontal: false, vertical: true)
                            let detail = detailFor(entry)
                            if !detail.isEmpty {
                                Text(detail)
                                    .hkFont(14)
                                    .lineSpacing(3)
                                    .foregroundStyle(palette.inkMuted)
                                    .multilineTextAlignment(.leading)
                                    .lineLimit(2)
                            }
                        }
                        Spacer(minLength: 4)
                        Image(systemName: "chevron.right")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(palette.inkMuted.opacity(0.55))
                            .padding(.top, 6)
                    }
                    .padding(.horizontal, 18)
                    .padding(.vertical, 12)
                    .background {
                        if isHighlighted {
                            RoundedRectangle(cornerRadius: 16, style: .continuous)
                                .fill(palette.accent.opacity(0.12))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 16, style: .continuous)
                                        .strokeBorder(palette.accent.opacity(0.45), lineWidth: 1)
                                )
                                .padding(.horizontal, 10)
                        }
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(HakoniwaPressStyle())
                .id("decision-\(entry.id)")
            }

            if pendingDecisions.count > 3 {
                Button {
                    withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) { showAllDecisions.toggle() }
                } label: {
                    Text(showAllDecisions ? "收起" : "展开其余 \(pendingDecisions.count - 3) 项")
                        .hkFont(13.5, .medium)
                        .foregroundStyle(palette.inkSecondary)
                        .spaceTextHalo()
                        .padding(.horizontal, 18)
                        .frame(minHeight: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.bottom, 4)
        .spaceTextHalo()
    }

    // MARK: - 主线与关注

    private func leadPost(_ compass: LeadCompass) -> some View {
        let access = life.deskAccess
        let isBusy = busyIDs.contains(compass.id) || adhd.busy
        return HStack(alignment: .top, spacing: 12) {
            MuseFeedGlyph(symbol: "sun.horizon.fill", tint: Color(red: 0.86, green: 0.54, blue: 0.14))

            VStack(alignment: .leading, spacing: 8) {
                Text(compass.title)
                    .hkFont(16.5, .bold)
                    .foregroundStyle(palette.inkPrimary)
                    .spaceTextHalo()

                let body = [compass.whyNow, compass.halfStep].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: "\n")
                if !body.isEmpty {
                    Text(body)
                        .hkFont(14.5)
                        .lineSpacing(3.5)
                        .foregroundStyle(palette.inkSecondary)
                        .spaceTextHalo()
                }

                microActionBar(
                    id: "lead:\(compass.id)",
                    primaryLabel: isBusy ? "开启中…" : "立即开始",
                    primaryIcon: "wand.and.stars",
                    trailingTime: "今天主线",
                    onDiscuss: {
                        Task {
                            await life.askAboutDeskCard(id: compass.id, title: compass.title,
                                                        action: compass.actionPayload, summary: body,
                                                        prefill: "聊聊今天的主线「\(compass.title)」：", access: access)
                        }
                    },
                    onPrimary: {
                        guard !isBusy else { return }
                        busyIDs.insert(compass.id)
                        Task {
                            defer { busyIDs.remove(compass.id) }
                            let ok = await adhd.startSession(kind: "body_doubling", title: compass.title, durationMin: 25)
                            HibiHaptics.result(ok)
                            if ok {
                                life.showNotice("已开启 25 分钟专注")
                            } else {
                                life.showNotice("开启专注失败，请稍后再试")
                            }
                        }
                    }
                )
            }
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 16)
    }

    private func curatedPost(_ card: CuratedDeskCard) -> some View {
        let shown = life.spaceDesk
        let access = life.deskAccess
        let isBusy = busyIDs.contains(card.id)
        return HStack(alignment: .top, spacing: 12) {
            MuseFeedGlyph(symbol: "magnifyingglass", tint: Color(red: 0.24, green: 0.46, blue: 0.86))

            VStack(alignment: .leading, spacing: 8) {
                Text(card.title)
                    .hkFont(16.5, .bold)
                    .foregroundStyle(palette.inkPrimary)
                    .spaceTextHalo()

                if let summary = card.summary, !summary.isEmpty {
                    Text(summary)
                        .hkFont(14.5)
                        .lineSpacing(3.5)
                        .foregroundStyle(palette.inkSecondary)
                        .spaceTextHalo()
                }

                microActionBar(
                    id: "card:\(card.id)",
                    primaryLabel: isBusy ? "处理中…" : "做完了",
                    primaryIcon: "checkmark",
                    trailingTime: card.badge ?? "关注",
                    onDiscuss: {
                        Task {
                            await life.askAboutDeskCard(id: card.id, title: card.title,
                                                        action: card.actionPayload, summary: card.summary,
                                                        prefill: "关于「\(card.title)」，", access: access)
                        }
                    },
                    onPrimary: {
                        guard !isBusy else { return }
                        complete(id: card.id, deskAccess: access) {
                            guard let shown, access == life.deskAccess else { return false }
                            return await life.markDeskCardDone(card.id, shown: shown)
                        }
                    }
                )
            }
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 16)
    }

    // MARK: - 约定与专注勾选区

    private var trackingAndFocusSection: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 8) {
                ZStack {
                    Circle().fill(palette.mint.opacity(0.18)).frame(width: 18, height: 18)
                    Circle().fill(palette.mint).frame(width: 7, height: 7)
                }
                Text("专注与约定")
                    .hkFont(15, .semibold)
                    .foregroundStyle(palette.mint)
                Spacer()
            }

            let activeSessions = adhd.snapshot?.active_sessions ?? []
            ForEach(activeSessions) { active in
                let sessionRowID = "focus:\(active.session_id)"
                let ending = busyIDs.contains(sessionRowID)
                HStack(alignment: .top, spacing: 6) {
                    Button {
                        complete(id: sessionRowID) {
                            await adhd.endSession(active.session_id)
                        }
                    } label: {
                        ZStack {
                            if ending {
                                ProgressView().controlSize(.small)
                            } else {
                                RoundedRectangle(cornerRadius: 6, style: .continuous)
                                    .strokeBorder(palette.mint, lineWidth: 2)
                                    .frame(width: 22, height: 22)
                                Circle().fill(palette.mint).frame(width: 8, height: 8)
                            }
                        }
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(HakoniwaPressStyle(scale: 0.90))
                    .padding(.leading, -11)
                    .padding(.top, -9)
                    .disabled(ending)
                    .accessibilityLabel("完成当前专注")

                    VStack(alignment: .leading, spacing: 3) {
                        Text(active.title.isEmpty ? "专注进行中" : active.title)
                            .hkFont(15.5, .semibold)
                            .foregroundStyle(palette.inkPrimary)
                            .spaceTextHalo()
                        if ending {
                            Text("正在结束…")
                                .hkFont(13.5, .regular, mono: true)
                                .foregroundStyle(palette.mint)
                        } else if let target = ADHDSessionStore.parseISODate(active.target_at), target > Date() {
                            HStack(spacing: 4) {
                                Text("剩余")
                                Text(timerInterval: Date()...target, countsDown: true)
                                Text("· 点左边方框收个尾")
                            }
                            .hkFont(13.5, .regular, mono: true)
                            .foregroundStyle(palette.inkMuted)
                            .spaceTextHalo()
                        } else if let rem = active.remaining_sec, rem > 0 {
                            Text("剩余 \(rem < 60 ? "不到 1 分钟" : "\(rem / 60) 分钟") · 点左边方框收个尾")
                                .hkFont(13.5, .regular, mono: true)
                                .foregroundStyle(palette.inkMuted)
                                .spaceTextHalo()
                        }
                    }

                    Spacer(minLength: 6)

                    if !ending {
                        Button {
                            guard !adhd.busy else { return }
                            HibiHaptics.light()
                            Task {
                                let ok = await adhd.extendSession(active.session_id, addMinutes: 10)
                                if ok {
                                    life.showNotice("已延长 10 分钟")
                                } else {
                                    life.showNotice("延长失败，请稍后再试")
                                }
                            }
                        } label: {
                            Text("+10m")
                                .hkFont(12.5, .semibold, mono: true)
                                .foregroundStyle(palette.inkPrimary)
                                .padding(.horizontal, 11)
                                .frame(minHeight: 32)
                                .background(palette.surfaceMuted, in: Capsule())
                                .overlay(Capsule().strokeBorder(palette.divider, lineWidth: 0.75))
                                .frame(minHeight: 44)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(HakoniwaPressStyle())
                        .disabled(adhd.busy)
                        .padding(.top, -9)
                        .accessibilityLabel("延长当前专注 10 分钟")
                    }
                }
            }

            ForEach(life.actionablePromises) { item in
                let rowID = "promise:\(item.id)"
                let title = item.person.isEmpty ? item.what : "答应 \(item.person)：\(item.what)"
                let sub = item.inDays.map { $0 <= 0 ? "今天到期" : "\($0) 天后到期" } ?? "约定"
                checkRow(
                    title: title,
                    subtitle: sub,
                    busy: busyIDs.contains(rowID),
                    onCheck: {
                        complete(id: rowID) {
                            await life.completePromise(item.id)
                        }
                    },
                    onDefer: {
                        HibiHaptics.light()
                        life.deferCardOnPhone(rowID, kind: "promise", title: title)
                    }
                )
            }

            ForEach(life.actionableMailTodos) { item in
                let rowID = "mail:\(item.id)"
                checkRow(
                    title: item.ids.count > 1 ? "整组 \(item.ids.count) 封 · 最新：\(item.action)" : item.action,
                    subtitle: [item.domain, item.deadlineLabel].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · "),
                    busy: busyIDs.contains(rowID),
                    onCheck: {
                        complete(id: rowID, reportsOwnError: true) {
                            await life.markMailTodoDone(item)
                        }
                    },
                    onDefer: {
                        HibiHaptics.light()
                        life.deferCardOnPhone(rowID, kind: "mail", title: item.action)
                    }
                )
            }

            let pins = life.spaceDesk?.desktopPins ?? []
            if !pins.isEmpty {
                VStack(alignment: .leading, spacing: 8) {
                    Text("留到电脑")
                        .hkFont(13, .semibold)
                        .foregroundStyle(palette.inkMuted)
                    ForEach(pins) { pin in
                        let pinKey = "unpin:\(pin.id)"
                        let pinBusy = busyIDs.contains(pinKey)
                        HStack {
                            Text(pin.title?.isEmpty == false ? (pin.title ?? pin.id) : pin.id)
                                .hkFont(14)
                                .foregroundStyle(palette.inkSecondary)
                                .spaceTextHalo()
                                .lineLimit(1)
                            Spacer()
                            Button(pinBusy ? "处理中…" : "拿回手机") {
                                guard !pinBusy else { return }
                                HibiHaptics.light()
                                busyIDs.insert(pinKey)
                                Task {
                                    defer { busyIDs.remove(pinKey) }
                                    await life.unpinDesktopCard(pin.id)
                                }
                            }
                            .hkFont(12.5, .medium)
                            .foregroundStyle(palette.inkMuted)
                            .frame(minHeight: 44)
                            .contentShape(Rectangle())
                            .buttonStyle(.plain)
                            .disabled(pinBusy)
                        }
                    }
                }
                .padding(.top, 4)
            }

            let hasActiveFocus = !activeSessions.isEmpty
            let hasDeparture = activeSessions.contains(where: { $0.kind == "departure" })
            if !hasActiveFocus || !hasDeparture {
                WrappingFlowRow(spacing: 8) {
                    if !hasActiveFocus {
                        SpaceActionPill(label: adhd.busy ? "开启中…" : "一起做 25m", style: .secondary) {
                            guard !adhd.busy else { return }
                            HibiHaptics.light()
                            Task { _ = await adhd.startSession(kind: "body_doubling", title: life.visibleLeadCompass?.title ?? "专注一会", durationMin: 25) }
                        }
                        .disabled(adhd.busy)
                    }
                    if !hasDeparture {
                        SpaceActionPill(label: "出门倒计时", style: .secondary) {
                            guard !adhd.busy else { return }
                            HibiHaptics.light()
                            Task { _ = await adhd.startSession(kind: "departure", title: "准备出门", durationMin: 30) }
                        }
                        .disabled(adhd.busy)
                    }
                    if !hasActiveFocus, let ig = adhd.snapshot?.micro_ignition {
                        SpaceActionPill(label: "2 分钟启动", style: .secondary) {
                            guard !adhd.busy else { return }
                            HibiHaptics.light()
                            Task { _ = await adhd.startSession(kind: "micro_ignition", title: ig.half_step, durationMin: 2) }
                        }
                        .disabled(adhd.busy)
                    }
                }
                .opacity(adhd.busy ? 0.6 : 1)
                .padding(.top, 2)
            }
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 18)
    }

    // MARK: - 通用行组件

    private func focusHighlightedDecisionIfNeeded(proxy: ScrollViewProxy) {
        guard let targetID = life.highlightedDecisionID, !targetID.isEmpty else { return }
        guard let idx = pendingDecisions.firstIndex(where: { $0.id == targetID }) else { return }
        if idx >= 3 && !showAllDecisions {
            showAllDecisions = true
        }
        Task { @MainActor in
            try? await Task.sleep(for: .milliseconds(120))
            withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                proxy.scrollTo("decision-\(targetID)", anchor: .center)
            }
            try? await Task.sleep(for: .seconds(3.5))
            if life.highlightedDecisionID == targetID {
                withAnimation(reduceMotion ? nil : .easeOut(duration: 0.35)) {
                    life.highlightedDecisionID = nil
                }
            }
        }
    }

    private func complete(id: String, deskAccess: HakoniwaModel.DeskAccess? = nil, reportsOwnError: Bool = false, action: @escaping () async -> Bool) {
        guard busyIDs.insert(id).inserted else { return }
        HibiHaptics.light()
        Task {
            let ok = await action()
            busyIDs.remove(id)
            if let deskAccess, life.deskAccess != deskAccess { return }
            HibiHaptics.result(ok)
            if ok {
                life.triggerAvatarCelebrate()
            } else if !reportsOwnError {
                life.showNotice(deskAccess == nil ? "未能确认完成，请刷新后重试" : "未能确认完成，请核对当前台面")
            }
        }
    }

    private func checkRow(
        title: String,
        subtitle: String,
        busy: Bool,
        onCheck: @escaping () -> Void,
        onDefer: @escaping () -> Void
    ) -> some View {
        HStack(alignment: .top, spacing: 6) {
            Button(action: onCheck) {
                ZStack {
                    if busy {
                        ProgressView().controlSize(.small)
                    } else {
                        RoundedRectangle(cornerRadius: 6, style: .continuous)
                            .strokeBorder(palette.inkMuted.opacity(0.55), lineWidth: 1.6)
                            .frame(width: 22, height: 22)
                    }
                }
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
            }
            .buttonStyle(HakoniwaPressStyle(scale: 0.90))
            .padding(.leading, -11)
            .padding(.top, -9)
            .disabled(busy)
            .accessibilityLabel("完成「\(title)」")

            VStack(alignment: .leading, spacing: 3) {
                Text(title)
                    .hkFont(15.5, .semibold)
                    .foregroundStyle(palette.inkPrimary)
                    .multilineTextAlignment(.leading)
                    .spaceTextHalo()
                if !subtitle.isEmpty {
                    Text(busy ? "正在确认…" : subtitle)
                        .hkFont(13.5)
                        .foregroundStyle(palette.inkMuted)
                        .multilineTextAlignment(.leading)
                        .spaceTextHalo()
                }
            }

            Spacer(minLength: 8)

            Menu {
                Button("标为完成", action: onCheck)
                Button("留到电脑", action: onDefer)
            } label: {
                Image(systemName: "ellipsis")
                    .rotationEffect(.degrees(90))
                    .font(.system(size: 14))
                    .foregroundStyle(palette.inkMuted.opacity(0.75))
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .padding(.trailing, -10)
            .padding(.top, -9)
            .accessibilityLabel("更多操作")
        }
        .disabled(busy)
        .animation(reduceMotion ? nil : HakoniwaTheme.quick, value: busy)
    }

    private func microActionBar(
        id: String,
        primaryLabel: String?,
        primaryIcon: String,
        trailingTime: String,
        onDiscuss: @escaping () -> Void,
        onPrimary: @escaping () -> Void
    ) -> some View {
        HStack(spacing: 16) {
            Button {
                HibiHaptics.light()
                onDiscuss()
            } label: {
                HStack(spacing: 5) {
                    Image(systemName: "bubble.left")
                        .font(.system(size: 15, weight: .regular))
                    Text("讨论")
                        .hkFont(13.5, .medium)
                        .lineLimit(1)
                        .fixedSize(horizontal: true, vertical: false)
                }
                .foregroundStyle(palette.inkPrimary)
                .spaceTextHalo()
                .frame(minHeight: 44)
                .contentShape(Rectangle())
            }
            .buttonStyle(HakoniwaPressStyle())

            if let primaryLabel {
                Button(action: onPrimary) {
                    HStack(spacing: 5) {
                        Image(systemName: primaryIcon)
                            .font(.system(size: 14, weight: .medium))
                        Text(primaryLabel)
                            .hkFont(13.5, .medium)
                            .lineLimit(1)
                            .fixedSize(horizontal: true, vertical: false)
                    }
                    .foregroundStyle(palette.inkPrimary)
                    .spaceTextHalo()
                    .frame(minHeight: 44)
                    .contentShape(Rectangle())
                }
                .buttonStyle(HakoniwaPressStyle())
            }

            Spacer(minLength: 4)

            Text(trailingTime)
                .hkFont(12.5)
                .foregroundStyle(palette.inkMuted)
                .lineLimit(1)
        }
        .padding(.top, 2)
    }

    private func calendarIconParts(from iso: String) -> (month: String, day: String, weekday: String, time: String)? {
        let dayOnly = DateFormatter()
        dayOnly.locale = Locale(identifier: "en_US_POSIX")
        dayOnly.dateFormat = "yyyy-MM-dd"
        guard let date = (try? Date(iso, strategy: .iso8601))
            ?? (try? Date(iso, strategy: .iso8601.time(includingFractionalSeconds: true)))
            ?? dayOnly.date(from: iso) else { return nil }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        func part(_ format: String) -> String {
            formatter.dateFormat = format
            return formatter.string(from: date)
        }
        return (part("M月"), part("d"), part("EEE"), part("HH:mm"))
    }

    @ViewBuilder
    private func sleepDotGlyph(_ status: String) -> some View {
        switch status {
        case "full":
            Circle().fill(palette.mint).frame(width: 7, height: 7)
        case "ok":
            Circle().fill(palette.mint.opacity(0.62)).frame(width: 6, height: 6)
        case "short":
            Circle().strokeBorder(palette.accent, lineWidth: 1.8).frame(width: 6.5, height: 6.5)
        case "partial":
            Circle().strokeBorder(palette.inkMuted.opacity(0.55), lineWidth: 1.3).frame(width: 5.5, height: 5.5)
        default:
            Circle().fill(palette.divider).frame(width: 4.5, height: 4.5)
        }
    }

    private var sleepDotsAccessibilityLabel: String {
        let good = adhd.sleep7dDots.filter { $0.status == "full" || $0.status == "ok" }.count
        return "近七晚节律，\(good) 晚充足"
    }

    private func symbolFor(_ entry: DecisionEntry) -> String {
        switch entry {
        case .butler: "lightbulb.fill"
        case .ask: "bubble.left.and.exclamationmark.bubble.right.fill"
        case .draft: "envelope.fill"
        case .portrait: "heart.text.square.fill"
        case .handoff: "hammer.fill"
        case .mailTodo: "tray.full.fill"
        case .promise: "checkmark.seal.fill"
        }
    }

    private func tintFor(_ entry: DecisionEntry) -> Color {
        switch entry {
        case .butler: Color(red: 0.85, green: 0.56, blue: 0.14)
        case .ask: Color(red: 0.24, green: 0.48, blue: 0.90)
        case .draft: Color(red: 0.18, green: 0.62, blue: 0.44)
        case .portrait: Color(red: 0.82, green: 0.34, blue: 0.44)
        case .handoff: Color(red: 0.48, green: 0.38, blue: 0.84)
        case .mailTodo: Color(red: 0.32, green: 0.52, blue: 0.86)
        case .promise: Color(red: 0.20, green: 0.64, blue: 0.42)
        }
    }

    private func titleFor(_ entry: DecisionEntry) -> String {
        switch entry {
        case let .butler(b): b.title
        case let .ask(a): a.title
        case let .draft(d): "待发信件：\(d.subject ?? "无主题")"
        case let .portrait(p): p.text
        case let .handoff(h): (h.taskTitle?.isEmpty == false ? h.taskTitle : nil) ?? h.title
        case let .mailTodo(m): m.action
        case let .promise(p): p.person.isEmpty ? p.what : "答应 \(p.person)：\(p.what)"
        }
    }

    private func detailFor(_ entry: DecisionEntry) -> String {
        switch entry {
        case let .butler(b):
            return [b.did, b.why, b.detail].compactMap { $0 }.first(where: { !$0.isEmpty }) ?? "点开确认处理方式。"
        case let .ask(a):
            return a.text ?? "点开选一个方案。"
        case let .draft(d):
            return [d.why, d.body].compactMap { $0 }.first(where: { !$0.isEmpty }) ?? "点开检查正文并决定是否发出。"
        case let .portrait(p):
            return p.quotes.first.map { "出自你之前说的：「\($0.quote)」" } ?? "确认她对你的这条理解准不准。"
        case let .handoff(h):
            return [h.nijikaNote, h.note, h.summary].compactMap { $0 }.first(where: { !$0.isEmpty }) ?? "改动已准备好，点开看截图并决定是否上线。"
        case let .mailTodo(m):
            return m.summary ?? "点开标为已处理。"
        case let .promise(p):
            return p.inDays.map { $0 <= 0 ? "今天到期" : "\($0) 天后到期" } ?? "近期约定"
        }
    }
}

// 到期日是来源中的绝对日期，不是后台动态里的下次回看，也不从旧快照推算「今天」。
private struct TodayRenewals: View {
    let pulse: CompanionPulse

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if let note = pulse.renewalNote {
                Text(note).font(.footnote).foregroundStyle(.secondary)
            }
            ForEach(pulse.renewals) { item in
                ViewThatFits(in: .horizontal) {
                    HStack(alignment: .firstTextBaseline, spacing: 12) {
                        Text(item.title).fixedSize()
                        Spacer(minLength: 0)
                        detail(item).fixedSize()
                    }
                    VStack(alignment: .leading, spacing: 2) {
                        Text(item.title)
                        detail(item)
                    }
                }
                .font(.subheadline.weight(.medium))
                .accessibilityElement(children: .combine)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func detail(_ item: CompanionPulse.Renewal) -> some View {
        Text("\(item.date) · \(item.label)").monospacedDigit().foregroundStyle(.secondary)
    }
}
