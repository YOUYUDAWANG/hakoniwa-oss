import SwiftUI

enum SpacePillStyle {
    /// 全屏唯一最高优先级（琥珀实心）
    case primary
    /// 第 2 条及以后的推荐/答应动作（墨色实心，与拒绝纯文字明确区分）
    case recommended
    /// 中性轻底胶囊
    case secondary
}

/// 动作胶囊：彻底告别「答应和拒绝涂成同色灰胶囊」的模糊层次。
struct SpaceActionPill: View {
    @Environment(\.hkPalette) private var palette
    var label: String
    var style: SpacePillStyle = .secondary
    var action: () -> Void

    init(label: String, primary: Bool, action: @escaping () -> Void) {
        self.label = label
        self.style = primary ? .primary : .secondary
        self.action = action
    }

    init(label: String, style: SpacePillStyle = .secondary, action: @escaping () -> Void) {
        self.label = label
        self.style = style
        self.action = action
    }

    var body: some View {
        Button {
            if style != .secondary {
                HibiHaptics.light()
            }
            action()
        } label: {
            Text(label)
                .hkFont(14, style == .secondary ? .medium : .semibold)
                .foregroundStyle(textColor)
                .padding(.horizontal, 16)
                .frame(minHeight: 40)
                .background(fillColor, in: Capsule())
                .overlay {
                    if style == .secondary {
                        Capsule().strokeBorder(palette.divider, lineWidth: 0.75)
                    }
                }
                .frame(minHeight: 44)
                .contentShape(Rectangle())
        }
        .buttonStyle(HakoniwaPressStyle())
    }

    private var fillColor: Color {
        switch style {
        case .primary: palette.accent
        case .recommended: palette.inkButtonFill
        case .secondary: palette.surfaceMuted
        }
    }

    private var textColor: Color {
        switch style {
        case .primary: palette.accentInk
        case .recommended: palette.inkButtonText
        case .secondary: palette.inkPrimary
        }
    }
}

/// 不带底的轻文字按钮：拒绝、缓一缓、留回电脑一律走这个，绝不与推荐动作混淆。
struct SpaceQuietButton: View {
    @Environment(\.hkPalette) private var palette
    var label: String
    var tone: Color? = nil
    var action: () -> Void

    var body: some View {
        Button {
            HibiHaptics.light()
            action()
        } label: {
            Text(label)
                .hkFont(13.5, .medium)
                .foregroundStyle(tone ?? palette.inkMuted)
                .spaceTextHalo()
                .padding(.horizontal, 10)
                .frame(minHeight: 44)
                .contentShape(Rectangle())
        }
        .buttonStyle(HakoniwaPressStyle())
    }
}

/// 一件事的小标、标题、说明。
struct DeskEntryText: View {
    @Environment(\.hkPalette) private var palette
    var kicker: String?
    var title: String
    var detail: String?
    var lead: Bool = false

    var body: some View {
        VStack(alignment: .leading, spacing: lead ? 8 : 5) {
            if let kicker, !kicker.isEmpty {
                Text(kicker)
                    .hkFont(12, .semibold)
                    .foregroundStyle(palette.inkMuted)
            }
            Text(title)
                .hkFont(lead ? 22 : 16.5, lead ? .bold : .semibold)
                .kerning(lead ? -0.45 : -0.2)
                .foregroundStyle(palette.inkPrimary)
            if let detail, !detail.isEmpty {
                Text(detail)
                    .hkFont(lead ? 15 : 14)
                    .lineSpacing(3)
                    .foregroundStyle(palette.inkSecondary)
            }
        }
        .spaceTextHalo()
        .accessibilityElement(children: .combine)
    }
}

// MARK: - 1. 管家提案 / 提问卡（含判断依据展开 + 没看懂重写）

struct ButlerDecideRow: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    let item: DecideButlerItem
    var highlightPrimary: Bool
    var onCompleted: (() -> Void)? = nil
    @State private var answerText = ""
    @State private var writingAnswer = false
    @State private var showEvidence = false
    @State private var busy = false
    @FocusState private var answerFocused: Bool

    private var customOptions: [DecideOption] {
        (item.options ?? item.action?.options ?? []).filter { !$0.label.isEmpty }
    }

    private var deferID: String { "butler:\(item.id)" }

    private var approveStyle: SpacePillStyle { highlightPrimary ? .primary : .recommended }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            DeskEntryText(
                kicker: item.kind,
                title: item.title,
                detail: [item.did, item.why, item.detail].compactMap { $0 }.first(where: { !$0.isEmpty }),
                lead: highlightPrimary
            )

            if let ev = item.evidence, !ev.isEmpty {
                Button {
                    withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) { showEvidence.toggle() }
                } label: {
                    HStack(spacing: 4) {
                        Text(showEvidence ? "收起依据" : "看判断依据（\(ev.count)）")
                        Image(systemName: showEvidence ? "chevron.up" : "chevron.down")
                            .hkFont(9.5, .semibold)
                    }
                    .hkFont(12.5, .medium)
                    .foregroundStyle(palette.inkMuted)
                    .frame(minHeight: 36, alignment: .leading)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)

                if showEvidence {
                    VStack(alignment: .leading, spacing: 6) {
                        ForEach(ev) { row in
                            VStack(alignment: .leading, spacing: 2) {
                                Text(row.label)
                                    .hkFont(11.5, .semibold)
                                    .foregroundStyle(palette.inkMuted)
                                Text(row.text)
                                    .hkFont(13)
                                    .foregroundStyle(palette.inkSecondary)
                            }
                        }
                    }
                    .padding(11)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                }
            }

            if life.owner {
                if item.isQuestion {
                    questionControls
                } else {
                    proposalControls
                }
            }
        }
        .opacity(busy ? 0.55 : 1)
        .disabled(busy)
    }

    private var deferButton: some View {
        SpaceQuietButton(label: "留到电脑") {
            guard !busy else { return }
            withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                life.deferCardOnPhone(deferID, kind: "butler", title: item.title)
            }
            onCompleted?()
        }
    }

    @ViewBuilder
    private var t3JumpButton: some View {
        if let target = item.t3JumpTarget {
            SpaceQuietButton(label: "进工坊看上下文 ›", tone: palette.accentText) {
                guard !busy else { return }
                onCompleted?()
                Task { @MainActor in
                    try? await Task.sleep(for: .milliseconds(260))
                    life.openT3Thread(target)
                }
            }
        }
    }

    @ViewBuilder
    private var questionControls: some View {
        if writingAnswer || customOptions.isEmpty {
            HStack(spacing: 8) {
                TextField("回一句…", text: $answerText, prompt: Text("回一句…").foregroundStyle(palette.inkMuted))
                    .focused($answerFocused)
                    .hkFont(15)
                    .foregroundStyle(palette.inkPrimary)
                    .padding(.horizontal, 14)
                    .frame(minHeight: 38)
                    .background(palette.surface, in: Capsule())
                    .submitLabel(.send)
                    .onSubmit(sendAnswer)
                SpaceActionPill(label: "回答", style: approveStyle, action: sendAnswer)
                    .disabled(cleanAnswer.isEmpty)
                    .opacity(cleanAnswer.isEmpty ? 0.5 : 1)
            }
            HStack(spacing: 8) {
                if !customOptions.isEmpty {
                    SpaceQuietButton(label: "取消") {
                        answerText = ""
                        withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) { writingAnswer = false }
                    }
                }
                t3JumpButton
                deferButton
            }
        } else {
            let hasExplicitRec = customOptions.contains(where: { $0.recommended == true })
            WrappingFlowRow(spacing: 8) {
                ForEach(Array(customOptions.enumerated()), id: \.offset) { idx, opt in
                    let isRec = hasExplicitRec ? (opt.recommended == true) : (idx == 0)
                    SpaceActionPill(label: opt.label, style: isRec ? approveStyle : .secondary) {
                        run { await life.replyButlerItem(item.id, answer: opt.label) }
                    }
                }
                SpaceQuietButton(label: "自己回一句") {
                    withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) { writingAnswer = true }
                    answerFocused = true
                }
                t3JumpButton
                deferButton
            }
        }
    }

    private var proposalControls: some View {
        WrappingFlowRow(spacing: 8) {
            SpaceActionPill(label: customOptions.first(where: { $0.does == "accept" })?.label ?? "就这么做", style: approveStyle) {
                run { await life.decideButlerItem(item.id, decision: "accept") }
            }
            SpaceQuietButton(label: customOptions.first(where: { $0.does == "reject" })?.label ?? "先不用") {
                run { await life.decideButlerItem(item.id, decision: "reject") }
            }
            SpaceQuietButton(label: "缓一缓") {
                run { await life.decideButlerItem(item.id, decision: "later") }
            }
            t3JumpButton
            SpaceQuietButton(label: "没看懂") {
                run { await life.markButlerItemUnclear(item.id) }
            }
            deferButton
        }
    }

    private var cleanAnswer: String { answerText.trimmingCharacters(in: .whitespacesAndNewlines) }

    private func sendAnswer() {
        let text = cleanAnswer
        guard !text.isEmpty else { return }
        answerText = ""
        writingAnswer = false
        run { await life.replyButlerItem(item.id, answer: text) }
    }

    private func run(_ work: @escaping () async -> Void) {
        guard !busy else { return }
        busy = true
        Task {
            life.error = nil
            await work()
            busy = false
            if life.error == nil {
                onCompleted?()
            }
        }
    }
}

// MARK: - 2. Loop 提问卡

struct LoopAskRow: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(HakoniwaModel.self) private var life
    let card: LoopAskCard
    var highlightPrimary: Bool
    var onCompleted: (() -> Void)? = nil
    @State private var busy = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            DeskEntryText(kicker: "等你确认", title: card.title, detail: card.text, lead: highlightPrimary)
            if life.owner {
                WrappingFlowRow(spacing: 8) {
                    ForEach(Array(card.options.enumerated()), id: \.offset) { idx, option in
                        let isRec = (card.recommend ?? 0) == idx
                        if isRec {
                            SpaceActionPill(label: option, style: highlightPrimary ? .primary : .recommended) {
                                submitChoice(idx)
                            }
                        } else {
                            SpaceQuietButton(label: option) {
                                submitChoice(idx)
                            }
                        }
                    }
                    SpaceQuietButton(label: "留到电脑") {
                        guard !busy else { return }
                        withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                            life.deferCardOnPhone("ask:\(card.id)", kind: "ask", title: card.title)
                        }
                        onCompleted?()
                    }
                }
            }
        }
        .opacity(busy ? 0.55 : 1)
        .disabled(busy)
    }

    private func submitChoice(_ idx: Int) {
        guard !busy else { return }
        busy = true
        Task {
            life.error = nil
            await life.answerLoopCard(card.id, choice: idx)
            busy = false
            if life.error == nil { onCompleted?() }
        }
    }
}

// MARK: - 3. 待发信件（完整收件人/抄送确认 + 原生改草稿后发）

struct OutboxDraftRow: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    let draft: OutboxDraft
    var highlightPrimary: Bool
    var showKicker: Bool = true
    var onCompleted: (() -> Void)? = nil
    @State private var showBody = false
    @State private var showEditor = false
    @State private var busy = false
    @State private var confirmingSend = false
    @State private var confirmingDiscard = false

    private var recipient: String {
        let raw = draft.to.first ?? "对方"
        let trimSet = CharacterSet.whitespacesAndNewlines.union(CharacterSet(charactersIn: "\"'"))
        let name = raw.split(separator: "<").first.map(String.init)?.trimmingCharacters(in: trimSet) ?? ""
        let first = name.isEmpty ? raw.trimmingCharacters(in: trimSet) : name
        return draft.to.count > 1 ? "\(first) 等 \(draft.to.count) 人" : first
    }

    private var fullDeliverySummary: String {
        var lines: [String] = []
        if !draft.to.isEmpty { lines.append("收件人：\(draft.to.joined(separator: "、"))") }
        if !draft.cc.isEmpty { lines.append("抄送：\(draft.cc.joined(separator: "、"))") }
        lines.append("主题：\(subject)")
        return lines.joined(separator: "\n")
    }

    private var subject: String { draft.subject ?? "（无主题）" }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            DeskEntryText(kicker: showKicker ? "待发信件" : nil, title: "给\(recipient)：\(subject)", detail: draft.why, lead: highlightPrimary)
            if let text = draft.body, !text.isEmpty {
                Text(text)
                    .lineLimit(showBody ? nil : 2)
                    .hkFont(14)
                    .lineSpacing(3)
                    .foregroundStyle(palette.inkSecondary)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            } else {
                Text("无正文").hkFont(14).foregroundStyle(palette.inkMuted)
            }
            WrappingFlowRow(spacing: 10) {
                if !showBody {
                    SpaceActionPill(label: life.owner ? "查看并发送" : "查看正文", style: highlightPrimary ? .primary : .recommended) {
                        showBody = true
                    }
                } else if life.owner {
                    SpaceActionPill(label: "发送", style: .primary) { confirmingSend = true }
                }
                if life.owner {
                    SpaceActionPill(label: "修改", style: .secondary) { showEditor = true }
                }
                Menu {
                    if showBody { Button("收起正文") { showBody = false } }
                    Button("留到电脑") {
                        life.deferCardOnPhone("draft:\(draft.id)", kind: "draft", title: draft.subject ?? "待发信件")
                        onCompleted?()
                    }
                    if life.owner {
                        Button("丢弃草稿", role: .destructive) { confirmingDiscard = true }
                    }
                } label: {
                    Image(systemName: "ellipsis").frame(width: 44, height: 44)
                }
                .accessibilityLabel("更多草稿操作")
            }
        }
        .opacity(busy ? 0.55 : 1)
        .disabled(busy)
        .animation(reduceMotion ? nil : HakoniwaTheme.panel, value: showBody)
        .onChange(of: draft) { _, _ in
            showBody = false
            confirmingSend = false
        }
        .confirmationDialog("确认发送这封信？", isPresented: $confirmingSend, titleVisibility: .visible) {
            Button("确认发送") {
                run { await life.sendOutboxDraft(draft.id) }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text([fullDeliverySummary, draft.body ?? ""].joined(separator: "\n\n"))
        }
        .confirmationDialog("不发这封信？", isPresented: $confirmingDiscard, titleVisibility: .visible) {
            Button("不发，丢掉草稿", role: .destructive) {
                run { await life.cancelOutboxDraft(draft.id) }
            }
            Button("取消", role: .cancel) {}
        }
        .sheet(isPresented: $showEditor) {
            OutboxDraftEditorSheet(draft: draft, onSent: onCompleted)
                .environment(life)
                .environment(\.hkPalette, palette)
        }
    }

    private func run(_ work: @escaping () async -> Bool) {
        guard !busy else { return }
        busy = true
        Task {
            let ok = await work()
            busy = false
            HibiHaptics.result(ok)
            if ok { onCompleted?() }
        }
    }
}

private struct OutboxDraftEditorSheet: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss
    let draft: OutboxDraft
    var onSent: (() -> Void)? = nil

    @State private var toText: String
    @State private var subjectText: String
    @State private var bodyText: String
    @State private var confirming = false
    @State private var sending = false

    init(draft: OutboxDraft, onSent: (() -> Void)? = nil) {
        self.draft = draft
        self.onSent = onSent
        _toText = State(initialValue: draft.to.joined(separator: ", "))
        _subjectText = State(initialValue: draft.subject ?? "")
        _bodyText = State(initialValue: draft.body ?? "")
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    field("收件人（多个用逗号隔开）") {
                        TextField("name@example.com", text: $toText)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                    }
                    field("主题") {
                        TextField("主题", text: $subjectText)
                    }
                    VStack(alignment: .leading, spacing: 6) {
                        Text("正文")
                            .hkFont(12.5, .semibold)
                            .foregroundStyle(palette.inkMuted)
                        TextEditor(text: $bodyText)
                            .hkFont(15)
                            .foregroundStyle(palette.inkPrimary)
                            .scrollContentBackground(.hidden)
                            .frame(minHeight: 220)
                            .padding(10)
                            .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    }
                }
                .padding(18)
            }
            .scrollDismissesKeyboard(.interactively)
            .hkKeyboardDismissToolbar()
            .background(palette.canvas.ignoresSafeArea())
            .navigationTitle("修改草稿")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(sending ? "发送中…" : "发送") { confirming = true }
                        .disabled(sending || toText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .confirmationDialog("发送修改后的信件？", isPresented: $confirming, titleVisibility: .visible) {
                Button("确认发送") {
                    let recipients = toText.split(separator: ",").map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
                    sending = true
                    Task {
                        let ok = await life.sendOutboxDraft(draft.id, editedTo: recipients, editedSubject: subjectText, editedBody: bodyText)
                        sending = false
                        HibiHaptics.result(ok)
                        if ok {
                            dismiss()
                            onSent?()
                        }
                    }
                }
                Button("取消", role: .cancel) {}
            } message: {
                Text("收件人：\(toText)\n主题：\(subjectText)\n\n\(bodyText)")
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .tint(palette.accent)
    }

    private func field<C: View>(_ label: String, @ViewBuilder content: () -> C) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(label)
                .hkFont(12.5, .semibold)
                .foregroundStyle(palette.inkMuted)
            content()
                .hkFont(15)
                .foregroundStyle(palette.inkPrimary)
                .padding(.horizontal, 12)
                .frame(minHeight: 42)
                .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        }
    }
}

// MARK: - 4. 来信待办 / 到期约定 / 画像纠偏（补齐被砍掉的三类拍板）

struct MailTodoRow: View {
    @Environment(HakoniwaModel.self) private var life
    let item: DecideMailTodoItem
    var highlightPrimary: Bool
    var onCompleted: (() -> Void)? = nil
    @State private var busy = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            let kicker = [item.domain.isEmpty ? "来信需办" : item.domain, item.deadlineLabel].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
            DeskEntryText(kicker: kicker, title: item.action, detail: item.summary, lead: highlightPrimary)
            if life.owner {
                WrappingFlowRow(spacing: 8) {
                    SpaceActionPill(label: item.completionTitle, style: highlightPrimary ? .primary : .recommended) {
                        guard !busy else { return }
                        busy = true
                        Task {
                            let ok = await life.markMailTodoDone(item)
                            busy = false
                            HibiHaptics.result(ok)
                            if ok { onCompleted?() }
                        }
                    }
                    SpaceQuietButton(label: "留到电脑") {
                        guard !busy else { return }
                        life.deferCardOnPhone("mail:\(item.id)", kind: "mail", title: item.action)
                        onCompleted?()
                    }
                }
            }
        }
        .opacity(busy ? 0.55 : 1)
        .disabled(busy)
    }
}

struct PromiseDecideRow: View {
    @Environment(HakoniwaModel.self) private var life
    let item: DecidePromiseItem
    var highlightPrimary: Bool
    var onCompleted: (() -> Void)? = nil
    @State private var busy = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            let dueLabel = item.inDays.map { $0 <= 0 ? "今天到期" : "\($0) 天后到期" } ?? "约定"
            let title = item.person.isEmpty ? item.what : "答应 \(item.person)：\(item.what)"
            DeskEntryText(kicker: dueLabel, title: title, detail: nil, lead: highlightPrimary)
            if life.owner {
                WrappingFlowRow(spacing: 8) {
                    SpaceActionPill(label: "做到了", style: highlightPrimary ? .primary : .recommended) {
                        guard !busy else { return }
                        busy = true
                        Task {
                            let ok = await life.completePromise(item.id)
                            busy = false
                            HibiHaptics.result(ok)
                            if ok { onCompleted?() }
                        }
                    }
                    SpaceQuietButton(label: "留到电脑") {
                        guard !busy else { return }
                        life.deferCardOnPhone("promise:\(item.id)", kind: "promise", title: title)
                        onCompleted?()
                    }
                }
            }
        }
        .opacity(busy ? 0.55 : 1)
        .disabled(busy)
    }
}

struct PortraitDecideRow: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    let item: DecidePortraitItem
    var highlightPrimary: Bool
    var onCompleted: (() -> Void)? = nil
    @State private var editing = false
    @State private var draftText = ""
    @State private var busy = false
    @State private var saveFailed = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            let quote = item.quotes.first?.quote
            DeskEntryText(kicker: "她对你的理解 · \(item.facetLabel)", title: item.text, detail: quote.map { "出处：「\($0)」" }, lead: highlightPrimary)
            if editing {
                HStack(spacing: 8) {
                    TextField("改成更准确的说法…", text: $draftText)
                        .hkFont(14.5)
                        .foregroundStyle(palette.inkPrimary)
                        .padding(.horizontal, 12)
                        .frame(minHeight: 38)
                        .background(palette.surface, in: Capsule())
                    SpaceActionPill(label: "保存", style: .recommended) {
                        guard !busy else { return }
                        busy = true
                        Task {
                            life.error = nil
                            let saved = await life.decidePortrait(item.id, decision: .correct(draftText))
                            saveFailed = !saved
                            if saved { editing = false }
                            busy = false
                            if saved { onCompleted?() }
                        }
                    }
                    .disabled(draftText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    SpaceQuietButton(label: "取消") { editing = false; saveFailed = false }
                }
            } else if life.owner {
                WrappingFlowRow(spacing: 8) {
                    SpaceActionPill(label: "对，记下来", style: highlightPrimary ? .primary : .recommended) {
                        guard !busy else { return }
                        busy = true
                        Task {
                            life.error = nil
                            let saved = await life.decidePortrait(item.id, decision: .confirm)
                            saveFailed = !saved
                            busy = false
                            if saved { onCompleted?() }
                        }
                    }
                    SpaceQuietButton(label: "我改一句") {
                        saveFailed = false
                        draftText = item.text
                        editing = true
                    }
                    SpaceQuietButton(label: "不对，别记") {
                        guard !busy else { return }
                        busy = true
                        Task {
                            life.error = nil
                            let saved = await life.decidePortrait(item.id, decision: .drop)
                            saveFailed = !saved
                            busy = false
                            if saved { onCompleted?() }
                        }
                    }
                }
            }
            if saveFailed {
                Text("没有确认保存，请核对后再试。")
                    .hkFont(13)
                    .foregroundStyle(palette.inkSecondary)
            }
        }
        .opacity(busy ? 0.55 : 1)
        .disabled(busy)
    }
}

// MARK: - 5. 工坊交付卡（可点开看截图/Diff/预览 + 完整三动作）

struct DevHandoffRow: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    let handoff: DevHandoff
    var highlightPrimary: Bool
    var showKicker: Bool = true
    var onCompleted: (() -> Void)? = nil
    @State private var askingRevise = false
    @State private var feedback = ""
    @State private var busy = false
    @State private var confirmingMerge = false
    @State private var confirmingDiscard = false

    private var displayTitle: String {
        (handoff.taskTitle?.isEmpty == false ? handoff.taskTitle : nil) ?? handoff.title
    }

    private var subtitleLine: String {
        let note = (handoff.nijikaNote ?? handoff.note ?? handoff.summary ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        var facts: [String] = []
        if let hand = handoff.coderLabel ?? handoff.coderHand, !hand.isEmpty {
            if let count = handoff.filesCount, count > 0 {
                facts.append("\(hand) 改了 \(count) 个文件")
            } else {
                facts.append(hand)
            }
        }
        if let checks = handoff.checksWords, !checks.isEmpty { facts.append(checks) }
        return [note, facts.joined(separator: " · ")].filter { !$0.isEmpty }.joined(separator: "\n")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Button {
                life.activeDeliverableID = handoff.deliverableId
            } label: {
                HStack(alignment: .top, spacing: 8) {
                    DeskEntryText(kicker: showKicker ? (handoff.stateShort ?? "等你验收") : nil, title: displayTitle, detail: subtitleLine, lead: highlightPrimary)
                    Spacer(minLength: 4)
                    Image(systemName: "chevron.right")
                        .hkFont(12, .semibold)
                        .foregroundStyle(palette.inkMuted)
                        .padding(.top, 4)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if askingRevise {
                VStack(alignment: .leading, spacing: 8) {
                    TextField("哪里要重改…", text: $feedback, prompt: Text("哪里要重改…").foregroundStyle(palette.inkMuted))
                        .hkFont(15)
                        .foregroundStyle(palette.inkPrimary)
                        .padding(.horizontal, 14)
                        .frame(minHeight: 38)
                        .background(palette.surface, in: Capsule())
                    HStack(spacing: 8) {
                        let clean = feedback.trimmingCharacters(in: .whitespacesAndNewlines)
                        SpaceActionPill(label: "让它重改", style: .recommended) {
                            guard !clean.isEmpty else { return }
                            feedback = ""
                            askingRevise = false
                            run { await life.reviseDeliverable(handoff.deliverableId, feedback: clean) }
                        }
                        .disabled(clean.isEmpty)
                        .opacity(clean.isEmpty ? 0.5 : 1)

                        SpaceQuietButton(label: "取消") {
                            feedback = ""
                            withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) { askingRevise = false }
                        }
                    }
                }
            } else {
                HStack(spacing: 8) {
                    if life.owner, handoff.canMerge != false {
                        SpaceActionPill(label: "采纳上线", style: highlightPrimary ? .primary : .recommended) { confirmingMerge = true }
                    }
                    SpaceActionPill(label: "看改动", style: .secondary) {
                        life.activeDeliverableID = handoff.deliverableId
                    }
                    if life.owner, handoff.canRevise != false {
                        SpaceQuietButton(label: "打回重改") {
                            withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) { askingRevise = true }
                        }
                    }
                    Spacer(minLength: 0)
                    Menu {
                        if life.owner, handoff.canDiscard != false {
                            Button("不要这份，清理分支", role: .destructive) {
                                confirmingDiscard = true
                            }
                        }
                        Button("留到电脑") {
                            guard !busy else { return }
                            withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                                life.deferCardOnPhone(handoff.deskCardID, kind: "handoff", title: displayTitle)
                            }
                            onCompleted?()
                        }
                    } label: {
                        Image(systemName: "ellipsis")
                            .hkFont(14, .semibold)
                            .foregroundStyle(palette.inkMuted)
                            .frame(width: 44, height: 44)
                            .contentShape(Rectangle())
                    }
                    .accessibilityLabel("更多交付操作")
                }
            }
        }
        .opacity(busy ? 0.55 : 1)
        .disabled(busy)
        .confirmationDialog("采纳并上线？", isPresented: $confirmingMerge, titleVisibility: .visible) {
            Button("采纳上线") {
                run {
                    if await life.mergeDeliverable(handoff.deliverableId) {
                        life.showNotice("已发起合并上线，稍后自动对账结果")
                        return true
                    }
                    return false
                }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("会把这次改动合进去并部署到线上：\(displayTitle)")
        }
        .confirmationDialog("丢弃这份改动并清理分支？", isPresented: $confirmingDiscard, titleVisibility: .visible) {
            Button("确认不要这份", role: .destructive) {
                run { await life.discardDeliverable(handoff.deliverableId) }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("会清理这份改动的分支，线上版本不受影响：\(displayTitle)")
        }
    }

    private func run(_ work: @escaping () async -> Bool) {
        guard !busy else { return }
        busy = true
        Task {
            let ok = await work()
            busy = false
            if ok { onCompleted?() }
        }
    }
}

/// 真正自动换行的胶囊流式布局。
struct WrappingFlowLayout: Layout {
    var spacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxWidth = proposal.width ?? .infinity
        var x: CGFloat = 0
        var y: CGFloat = 0
        var rowHeight: CGFloat = 0
        var usedWidth: CGFloat = 0

        for sub in subviews {
            let size = sub.sizeThatFits(.unspecified)
            if x > 0 && x + size.width > maxWidth {
                x = 0
                y += rowHeight + spacing
                rowHeight = 0
            }
            usedWidth = max(usedWidth, x + size.width)
            x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
        }
        return CGSize(width: min(maxWidth, usedWidth), height: y + rowHeight)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX
        var y = bounds.minY
        var rowHeight: CGFloat = 0

        for sub in subviews {
            let size = sub.sizeThatFits(.unspecified)
            if x > bounds.minX && x + size.width > bounds.maxX {
                x = bounds.minX
                y += rowHeight + spacing
                rowHeight = 0
            }
            sub.place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(size))
            x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
        }
    }
}

struct WrappingFlowRow<Content: View>: View {
    var spacing: CGFloat = 8
    @ViewBuilder var content: () -> Content

    var body: some View {
        WrappingFlowLayout(spacing: spacing) {
            content()
        }
    }
}
