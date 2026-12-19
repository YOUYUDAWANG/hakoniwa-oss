import SwiftUI

/// 主页动态小组件原生渲染器（Mini-PageKit）：与 Web 台面 desk-kit-widget.js 共用同一份 JSON 规格与 sanctuary_kv 双向状态。
struct MuseDeskKitView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette

    let creation: SanctuaryCreation
    var inline = false
    var onScopeChange: ((ChatScopeContext?) -> Void)? = nil
    var onOpenChat: (() -> Void)? = nil

    @State private var kitState = DeskKitState()
    @State private var loaded = false
    @State private var draftItem = ""
    @State private var remainingSec: Int = 0
    @State private var timerRunning = false
    @State private var timerTask: Task<Void, Never>?
    @State private var pendingSave: Task<Void, Never>?
    @State private var busyAction = false

    private var spec: DeskWidgetSpec {
        creation.widgetSpec ?? DeskWidgetSpec(title: creation.title)
    }

    private var widgetType: String {
        (creation.widgetType ?? "").lowercased()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                Text(spec.title)
                    .hkFont(18, .bold)
                    .foregroundStyle(palette.inkPrimary)
                    .spaceTextHalo()
                if let sub = spec.subtitle, !sub.isEmpty {
                    Text(sub)
                        .hkFont(13)
                        .foregroundStyle(palette.inkMuted)
                }
            }

            contentBody.disabled(!loaded)

            if let actions = spec.actions, !actions.isEmpty {
                HStack(spacing: 8) {
                    ForEach(Array(actions.enumerated()), id: \.element.id) { idx, act in
                        Button {
                            guard !busyAction else { return }
                            busyAction = true
                            HibiHaptics.light()
                            Task {
                                defer { busyAction = false }
                                await pendingSave?.value
                                onOpenChat?()
                                await life.askAboutSpace(.today, object: "kit:\(creation.slug)", label: spec.title,
                                                         prefill: act.prompt, kitSnapshot: snapshotData())
                            }
                        } label: {
                            Text(act.label)
                                .hkFont(13.5, .semibold)
                                .foregroundStyle(idx == 0 ? palette.surface : palette.inkPrimary)
                                .padding(.horizontal, 14)
                                .padding(.vertical, 9)
                                .background(
                                    idx == 0 ? palette.inkPrimary : palette.inkPrimary.opacity(0.08),
                                    in: Capsule()
                                )
                        }
                        .buttonStyle(HakoniwaPressStyle())
                        .disabled(busyAction || !loaded)
                    }
                }
                .padding(.top, 2)
            }
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 14)
        .task(id: "\(creation.slug)-\(creation.version)") {
            await loadKitState()
        }
        .onDisappear {
            timerTask?.cancel()
            timerRunning = false
        }
    }

    @ViewBuilder
    private var contentBody: some View {
        switch widgetType {
        case "metrics":
            metricsGrid(spec.metricItems ?? [])
        case "compare":
            compareBlock(
                options: spec.options ?? [],
                allowPick: spec.allowPick ?? true,
                selected: kitState.selected ?? "",
                onPick: { saveKitChange(DeskKitState(selected: $0)) }
            )
        case "schedule":
            scheduleBlock(
                blocks: spec.blocks ?? [],
                doneMap: kitState.done ?? [:],
                onToggle: { toggleKitItem($0, field: \.done) }
            )
        case "countdown":
            countdownBlock
        case "board":
            boardBlock
        default:
            checklistBlock(
                base: spec.checklistItems ?? [],
                allowAdd: spec.allowAdd ?? false,
                checked: kitState.checked ?? [:],
                added: kitState.added ?? [],
                onToggle: { toggleKitItem($0, field: \.checked) },
                onAdd: { addKitItem($0) }
            )
        }
    }

    private var boardBlock: some View {
        VStack(alignment: .leading, spacing: 14) {
            ForEach(spec.sections ?? []) { sec in
                VStack(alignment: .leading, spacing: 8) {
                    if let t = sec.title, !t.isEmpty {
                        Text(t)
                            .hkFont(13, .semibold)
                            .foregroundStyle(palette.inkMuted)
                    }
                    let cur = kitState.sections?[sec.id] ?? DeskKitState()
                    switch sec.type {
                    case "metrics":
                        metricsGrid(sec.metrics ?? [])
                    case "checklist":
                        checklistBlock(
                            base: sec.items ?? [],
                            allowAdd: sec.allowAdd ?? false,
                            checked: cur.checked ?? [:],
                            added: cur.added ?? [],
                            onToggle: { toggleKitItem($0, field: \.checked, section: sec.id) },
                            onAdd: { addKitItem($0, section: sec.id) }
                        )
                    case "compare":
                        compareBlock(
                            options: sec.options ?? [],
                            allowPick: sec.allowPick ?? true,
                            selected: cur.selected ?? "",
                            onPick: { saveKitChange(DeskKitState(selected: $0), section: sec.id) }
                        )
                    case "schedule":
                        scheduleBlock(
                            blocks: sec.blocks ?? [],
                            doneMap: cur.done ?? [:],
                            onToggle: { toggleKitItem($0, field: \.done, section: sec.id) }
                        )
                    default:
                        if let bodyText = sec.text, !bodyText.isEmpty {
                            Text(bodyText)
                                .hkFont(14.5)
                                .foregroundStyle(palette.inkSecondary)
                        }
                    }
                }
            }
        }
    }

    private func metricsGrid(_ items: [DeskMetricItem]) -> some View {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 120), alignment: .leading)], alignment: .leading, spacing: 12) {
            ForEach(items) { m in
                VStack(alignment: .leading, spacing: 2) {
                    Text(m.label)
                        .hkFont(12)
                        .foregroundStyle(palette.inkMuted)
                    Text(m.value)
                        .font(.system(size: 22, weight: .bold).monospacedDigit())
                        .foregroundStyle(metricToneColor(m.tone))
                    let sub = [m.delta, m.hint].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
                    if !sub.isEmpty {
                        Text(sub)
                            .font(.system(size: 12).monospacedDigit())
                            .foregroundStyle(palette.inkMuted)
                    }
                }
            }
        }
    }

    private func metricToneColor(_ tone: String?) -> Color {
        switch tone {
        case "up": return Color(red: 0.14, green: 0.62, blue: 0.48)
        case "down": return Color(red: 0.80, green: 0.24, blue: 0.30)
        default: return palette.inkPrimary
        }
    }
}

private extension MuseDeskKitView {
    func checklistBlock(
        base: [DeskChecklistItem],
        allowAdd: Bool,
        checked: [String: Bool],
        added: [DeskChecklistItem],
        onToggle: @escaping (String) -> Void,
        onAdd: @escaping (String) -> Void
    ) -> some View {
        let all = base + added
        let remaining = all.filter { !(checked[$0.id] ?? false) }.count
        return VStack(alignment: .leading, spacing: 8) {
            Text(remaining > 0 ? "还剩 \(remaining) 项" : "都勾完了")
                .hkFont(12.5)
                .foregroundStyle(palette.inkMuted)
            ForEach(all) { item in
                let done = checked[item.id] ?? false
                Button {
                    HibiHaptics.light()
                    onToggle(item.id)
                } label: {
                    HStack(alignment: .top, spacing: 10) {
                        Image(systemName: done ? "checkmark.square.fill" : "square")
                            .font(.system(size: 18))
                            .foregroundStyle(done ? Color(red: 0.14, green: 0.62, blue: 0.48) : palette.inkMuted)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.label)
                                .hkFont(15)
                                .strikethrough(done)
                                .foregroundStyle(done ? palette.inkMuted : palette.inkPrimary)
                            let meta = [item.qty, item.note].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
                            if !meta.isEmpty {
                                Text(meta)
                                    .hkFont(12)
                                    .foregroundStyle(palette.inkMuted)
                            }
                        }
                        Spacer(minLength: 0)
                    }
                    .padding(.vertical, 3)
                }
                .buttonStyle(.plain)
            }
            if allowAdd {
                HStack(spacing: 8) {
                    TextField("+ 临时加一项…", text: $draftItem)
                        .hkFont(14)
                        .submitLabel(.done)
                        .onSubmit {
                            let clean = draftItem.trimmingCharacters(in: .whitespacesAndNewlines)
                            guard !clean.isEmpty else { return }
                            draftItem = ""
                            onAdd(String(clean.prefix(80)))
                        }
                    if !draftItem.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        Button("加上") {
                            let clean = draftItem.trimmingCharacters(in: .whitespacesAndNewlines)
                            guard !clean.isEmpty else { return }
                            draftItem = ""
                            onAdd(String(clean.prefix(80)))
                        }
                        .hkFont(13, .semibold)
                    }
                }
                .padding(.top, 4)
            }
        }
    }

    func compareBlock(
        options: [DeskCompareOption],
        allowPick: Bool,
        selected: String,
        onPick: @escaping (String) -> Void
    ) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(options) { opt in
                let picked = !selected.isEmpty && selected == opt.id
                Button {
                    guard allowPick else { return }
                    HibiHaptics.light()
                    onPick(picked ? "" : opt.id)
                } label: {
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 8) {
                            if allowPick {
                                Image(systemName: picked ? "largecircle.fill.circle" : "circle")
                                    .font(.system(size: 16))
                                    .foregroundStyle(picked ? palette.inkPrimary : palette.inkMuted)
                            }
                            Text(opt.title)
                                .hkFont(15, .semibold)
                                .foregroundStyle(palette.inkPrimary)
                            if let badge = opt.badge, !badge.isEmpty {
                                Text(badge)
                                    .hkFont(11, .semibold)
                                    .padding(.horizontal, 7)
                                    .padding(.vertical, 2)
                                    .background(palette.inkPrimary.opacity(0.08), in: Capsule())
                            }
                            Spacer()
                            if let price = opt.price, !price.isEmpty {
                                Text(price)
                                    .font(.system(size: 14, weight: .semibold).monospacedDigit())
                                    .foregroundStyle(palette.inkSecondary)
                            }
                        }
                        if let note = opt.note, !note.isEmpty {
                            Text(note)
                                .hkFont(12.5)
                                .foregroundStyle(palette.inkMuted)
                        }
                        if let pros = opt.pros, !pros.isEmpty {
                            Text(pros.map { "+ \($0)" }.joined(separator: "  "))
                                .hkFont(12.5)
                                .foregroundStyle(Color(red: 0.14, green: 0.62, blue: 0.48))
                        }
                        if let cons = opt.cons, !cons.isEmpty {
                            Text(cons.map { "− \($0)" }.joined(separator: "  "))
                                .hkFont(12.5)
                                .foregroundStyle(Color(red: 0.80, green: 0.24, blue: 0.30))
                        }
                    }
                    .padding(.vertical, 4)
                }
                .buttonStyle(.plain)
            }
        }
    }

    func scheduleBlock(
        blocks: [DeskScheduleBlock],
        doneMap: [String: Bool],
        onToggle: @escaping (String) -> Void
    ) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(blocks) { blk in
                let done = doneMap[blk.id] ?? false
                Button {
                    HibiHaptics.light()
                    onToggle(blk.id)
                } label: {
                    HStack(alignment: .top, spacing: 10) {
                        Text(blk.time.isEmpty ? "—" : blk.time)
                            .font(.system(size: 13, weight: .semibold, design: .monospaced).monospacedDigit())
                            .foregroundStyle(Color(red: 0.72, green: 0.42, blue: 0.08))
                            .frame(minWidth: 46, alignment: .leading)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(blk.title)
                                .hkFont(15)
                                .strikethrough(done)
                                .foregroundStyle(done ? palette.inkMuted : palette.inkPrimary)
                            if let note = blk.note, !note.isEmpty {
                                Text(note)
                                    .hkFont(12)
                                    .foregroundStyle(palette.inkMuted)
                            }
                        }
                        Spacer(minLength: 0)
                    }
                    .padding(.vertical, 3)
                }
                .buttonStyle(.plain)
            }
        }
    }

    var countdownBlock: some View {
        let total = max(1, spec.seconds ?? 60)
        let shown = loaded ? remainingSec : total
        let mins = shown / 60
        let secs = shown % 60
        return VStack(alignment: .leading, spacing: 8) {
            if let lbl = spec.label, !lbl.isEmpty {
                Text(lbl).hkFont(13).foregroundStyle(palette.inkMuted)
            }
            Text(shown <= 0 ? "到了" : String(format: "%02d:%02d", mins, secs))
                .font(.system(size: 36, weight: .bold, design: .monospaced).monospacedDigit())
                .foregroundStyle(palette.inkPrimary)
            HStack(spacing: 10) {
                Button(timerRunning ? "暂停" : (shown <= 0 ? "已到" : "开始")) {
                    HibiHaptics.light()
                    toggleTimer()
                }
                .hkFont(14, .semibold)
                .padding(.horizontal, 16)
                .padding(.vertical, 8)
                .background(palette.inkPrimary, in: Capsule())
                .foregroundStyle(palette.surface)
                .disabled(shown <= 0)

                Button("重置") {
                    HibiHaptics.light()
                    timerTask?.cancel()
                    timerRunning = false
                    remainingSec = total
                    saveKitChange(DeskKitState(remaining: total))
                }
                .hkFont(14, .semibold)
                .padding(.horizontal, 16)
                .padding(.vertical, 8)
                .background(palette.inkPrimary.opacity(0.08), in: Capsule())
                .foregroundStyle(palette.inkPrimary)
            }
        }
    }

    func toggleTimer() {
        if timerRunning {
            timerTask?.cancel()
            timerRunning = false
            saveKitChange(DeskKitState(remaining: remainingSec))
            return
        }
        timerRunning = true
        timerTask = Task {
            while !Task.isCancelled && remainingSec > 0 {
                try? await Task.sleep(for: .seconds(1))
                guard !Task.isCancelled else { break }
                remainingSec = max(0, remainingSec - 1)
                if remainingSec == 0 {
                    timerRunning = false
                    saveKitChange(DeskKitState(remaining: 0), userInteraction: false)
                }
            }
        }
    }

    func toggleKitItem(_ id: String, field: WritableKeyPath<DeskKitState, [String: Bool]?>, section: String? = nil) {
        let current = section.map { kitState.sections?[$0] ?? DeskKitState() } ?? kitState
        var change = DeskKitState()
        change[keyPath: field] = [id: current[keyPath: field]?[id] != true]
        saveKitChange(change, section: section)
    }

    func addKitItem(_ text: String, section: String? = nil) {
        let item = DeskChecklistItem(id: "u_\(UUID().uuidString)", label: text)
        saveKitChange(DeskKitState(added: [item]), section: section)
    }

    func loadKitState() async {
        onScopeChange?(nil)
        loaded = false
        await pendingSave?.value
        let total = max(1, spec.seconds ?? 60)
        let raw = await life.sanctuaryKvGet(slug: creation.slug, key: "kit_state")
        guard !Task.isCancelled else { return }
        if let raw,
           let data = raw.data(using: .utf8),
           let decoded = try? JSONDecoder().decode(DeskKitState.self, from: data) {
            kitState = decoded
            remainingSec = decoded.remaining ?? total
        } else {
            kitState = DeskKitState()
            remainingSec = total
        }
        guard !Task.isCancelled else { return }
        loaded = true
        onScopeChange?(kitScope)
        if inline { life.visibleKitScopes[creation.slug] = kitScope }
        if life.pendingScope?.object == kitScope.object { life.pendingScope = kitScope }
    }

    func saveKitChange(_ change: DeskKitState, section: String? = nil, userInteraction: Bool = true) {
        let patch = kitState.apply(change, section: section)
        guard let data = try? JSONEncoder().encode(patch),
              let str = String(data: data, encoding: .utf8) else { return }
        let slug = creation.slug
        onScopeChange?(kitScope)
        if inline { life.visibleKitScopes[slug] = kitScope }
        if userInteraction || life.pendingScope?.object == "kit:\(slug)" {
            life.pendingScope = kitScope
        }
        let previous = pendingSave
        pendingSave = Task {
            await previous?.value
            if !(await life.sanctuaryKvSet(slug: slug, key: "kit_state", value: str)) {
                life.showNotice("没存上，请再试一次")
            }
        }
    }

    private var kitScope: ChatScopeContext {
        ChatScopeContext(area: "desk", object: "kit:\(creation.slug)", label: spec.title, kitSnapshot: snapshotData())
    }

    private func snapshotData() -> Data? {
        struct Snapshot: Encodable {
            let id: Int
            let slug: String
            let version: Int
            let state: DeskKitState
        }
        return try? JSONEncoder().encode(Snapshot(id: creation.id, slug: creation.slug, version: creation.version, state: kitState))
    }
}


struct ChatInlineKit: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    let slug: String
    var caption: String? = nil
    @State private var kit: SanctuaryCreation?
    @State private var expanded = true
    @State private var failed = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if let caption {
                HStack {
                    Button { expanded.toggle() } label: {
                        Label(caption, systemImage: expanded ? "chevron.down" : "chevron.right")
                            .hkFont(15, .semibold).foregroundStyle(palette.inkPrimary)
                    }
                    Spacer()
                    if life.workingCreation?.slug == slug {
                        Button("回到正文") { life.closeChatWork() }
                            .hkFont(14, .medium).frame(minHeight: 44)
                    } else {
                        if let kit, !kit.isDeskKit, !kit.isSample {
                            Button("边聊边改") { life.openChatWork(kit) }
                                .hkFont(14, .medium).frame(minHeight: 44)
                                .foregroundStyle(palette.accentText)
                        }
                        Button { life.activeSanctuarySlug = slug } label: {
                            Image(systemName: "arrow.up.left.and.arrow.down.right")
                                .frame(width: 44, height: 44)
                        }.accessibilityLabel("大窗打开")
                    }
                }
                .frame(minHeight: 40)
            }
            if expanded && life.workingCreation?.slug != slug {
                if let kit, kit.slug == slug {
                    if kit.isDeskKit {
                        MuseDeskKitView(creation: kit, inline: true)
                    } else if caption != nil {
                        SanctuaryCodeView(detail: kit, inline: true)
                            .id(kit.version)
                    }
                } else if caption != nil {
                    if failed {
                        Button("重新加载") { Task { await load() } }
                    } else {
                        ProgressView().frame(maxWidth: .infinity, minHeight: 88)
                    }
                }
            }
        }
        .task(id: life.workingCreation?.slug == slug ? nil : slug) {
            guard life.workingCreation?.slug != slug else { kit = nil; return }
            await load()
        }
    }

    private func load() async {
        failed = false
        let current = try? await life.fetchSanctuaryDetail(slug: slug, markSeen: false)
        guard !Task.isCancelled else { return }
        if let current, current.slug == slug, current.isDeskKit || current.codeHtml?.isEmpty == false {
            kit = current
        } else { failed = true }
    }
}
