import SwiftUI

struct ChatWidgetQuestion: Decodable, Equatable, Identifiable {
    var id: String
    var prompt: String
    var options: [ChatWidgetOption]
    var multi: Bool
    var allowCustom: Bool
    var required: Bool?
    var helpText: String?
}

extension ChatPart {
    var widgetQuestions: [ChatWidgetQuestion] {
        if let questions, !questions.isEmpty { return questions }
        return [.init(id: "q1", prompt: prompt ?? "请选择", options: options ?? [],
                      multi: mode == "multi", allowCustom: allowCustom ?? true, required: required ?? true, helpText: helpText)]
    }
}

struct ChatQuestionAnswers {
    var picks: [String: [String]] = [:]
    var custom: [String: String] = [:]

    mutating func select(_ value: String, for question: ChatWidgetQuestion) {
        if question.multi {
            var list = picks[question.id] ?? []
            if list.contains(value) { list.removeAll { $0 == value } } else { list.append(value) }
            picks[question.id] = list
        } else {
            picks[question.id] = [value]
            custom[question.id] = nil
        }
    }

    func values(for question: ChatWidgetQuestion) -> [String] {
        var values = picks[question.id] ?? []
        let text = (custom[question.id] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if question.allowCustom && !text.isEmpty {
            if !question.multi { return [text] }
            if !values.contains(text) { values.append(text) }
        }
        return values
    }

    func body(for card: ChatPart) -> [String: Any]? {
        let questions = card.widgetQuestions
        let allOptional = questions.allSatisfy { $0.required == false }
        var answers: [String: Any] = [:]
        for question in questions {
            let values = values(for: question)
            guard let first = values.first else {
                if question.required == false { continue }
                return nil
            }
            if card.questions?.isEmpty == false {
                answers[question.id] = question.multi ? values as Any : first as Any
            } else if question.multi {
                guard values.count >= (card.minSelect ?? 1), card.maxSelect.map({ $0 == 0 || values.count <= $0 }) ?? true else { return nil }
                return ["values": values]
            } else {
                return ["value": first]
            }
        }
        if card.questions?.isEmpty == false {
            return (answers.isEmpty && !allOptional) ? nil : ["answers": answers]
        }
        if allOptional {
            return questions.first?.multi == true ? ["values": [] as [String]] : ["value": ""]
        }
        return nil
    }
}

struct ChatQuestionButton: View {
    @Environment(\.hkPalette) private var palette
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    let card: ChatPart
    let disabled: Bool
    let submit: ([String: Any]) -> Void

    @State private var presented = false
    @State private var inlineDraft = ChatQuestionAnswers()
    @State private var showingInlineCustom = false

    var body: some View {
        let questions = card.widgetQuestions
        if questions.count == 1, let q = questions.first, !q.options.isEmpty, q.options.count <= 6 {
            inlineSingleQuestion(q)
        } else {
            SpaceActionPill(
                label: questions.count > 1 ? "展开回答（共 \(questions.count) 题）" : "填写回答",
                style: .primary
            ) {
                presented = true
            }
            .disabled(disabled)
            .opacity(disabled ? 0.5 : 1)
            .sheet(isPresented: $presented) {
                ChatQuestionSheet(card: card) { body, _ in
                    presented = false
                    submit(body)
                }
                .environment(\.hkPalette, palette)
            }
        }
    }

    @ViewBuilder
    private func inlineSingleQuestion(_ q: ChatWidgetQuestion) -> some View {
        let hasDescriptions = q.options.contains { ($0.description ?? "").isEmpty == false }
        VStack(alignment: .leading, spacing: 8) {
            if hasDescriptions {
                VStack(alignment: .leading, spacing: 6) {
                    ForEach(Array(q.options.enumerated()), id: \.element.id) { idx, option in
                        inlineOptionCard(option, index: idx, question: q)
                    }
                }
            } else {
                WrappingFlowRow(spacing: 8) {
                    ForEach(Array(q.options.enumerated()), id: \.element.id) { idx, option in
                        inlineOptionPill(option, index: idx, question: q)
                    }
                    if q.allowCustom && !showingInlineCustom {
                        SpaceActionPill(label: "自己写…", style: .secondary) {
                            withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                                showingInlineCustom = true
                            }
                        }
                        .disabled(disabled)
                    }
                    if !q.multi && q.required == false && !showingInlineCustom {
                        SpaceActionPill(label: "留空提交", style: .secondary) {
                            submitBlankOptional()
                        }
                        .disabled(disabled)
                    }
                }
            }

            if hasDescriptions && !showingInlineCustom && (q.allowCustom || (!q.multi && q.required == false)) {
                HStack(spacing: 8) {
                    if q.allowCustom {
                        SpaceActionPill(label: "自己补充…", style: .secondary) {
                            withAnimation(reduceMotion ? nil : HakoniwaTheme.snappy) {
                                showingInlineCustom = true
                            }
                        }
                        .disabled(disabled)
                    }
                    if !q.multi && q.required == false {
                        SpaceActionPill(label: "留空提交", style: .secondary) {
                            submitBlankOptional()
                        }
                        .disabled(disabled)
                    }
                }
            }

            if showingInlineCustom {
                HStack(spacing: 8) {
                    TextField(
                        "写一句你的决定…",
                        text: Binding(
                            get: { inlineDraft.custom[q.id] ?? "" },
                            set: {
                                inlineDraft.custom[q.id] = $0
                                if !q.multi && !$0.isEmpty { inlineDraft.picks[q.id] = nil }
                            }
                        )
                    )
                    .hkFont(14)
                    .foregroundStyle(palette.inkPrimary)
                    .padding(.horizontal, 12)
                    .frame(minHeight: 38)
                    .background(palette.canvas, in: Capsule())

                    SpaceActionPill(label: "确定", style: .primary) {
                        submitInlineCustomOrMulti(q)
                    }
                    .disabled(disabled || inlineDraft.body(for: card) == nil)
                }
            } else if q.multi {
                HStack(spacing: 8) {
                    Text("可多选")
                        .hkFont(12)
                        .foregroundStyle(palette.inkMuted)
                    Spacer()
                    SpaceActionPill(label: inlineDraft.values(for: q).isEmpty && q.required == false ? "留空提交" : "确认选择", style: .primary) {
                        submitInlineCustomOrMulti(q)
                    }
                    .disabled(disabled || inlineDraft.body(for: card) == nil)
                }
            }
        }
        .opacity(disabled ? 0.55 : 1)
    }

    private func inlineOptionPill(_ option: ChatWidgetOption, index: Int, question: ChatWidgetQuestion) -> some View {
        let selected = inlineDraft.values(for: question).contains(option.value)
        let isPrimary = option.style == "primary" || (!question.multi && index == 0 && question.options.allSatisfy { $0.style == nil })
        let style: SpacePillStyle = {
            if question.multi {
                return selected ? .recommended : .secondary
            }
            if option.style == "primary" { return .primary }
            return isPrimary ? .recommended : .secondary
        }()
        return SpaceActionPill(label: question.multi && selected ? "✓ \(option.label)" : option.label, style: style) {
            handleOptionTap(option, for: question)
        }
        .disabled(disabled)
    }

    private func inlineOptionCard(_ option: ChatWidgetOption, index: Int, question: ChatWidgetQuestion) -> some View {
        let selected = inlineDraft.values(for: question).contains(option.value)
        let emphasized = selected || option.style == "primary" || (!question.multi && index == 0 && question.options.allSatisfy { $0.style == nil })
        return Button {
            handleOptionTap(option, for: question)
        } label: {
            HStack(alignment: .center, spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(option.label)
                        .hkFont(14, .semibold)
                        .foregroundStyle(palette.inkPrimary)
                    if let desc = option.description, !desc.isEmpty {
                        Text(desc)
                            .hkFont(12.5)
                            .foregroundStyle(palette.inkMuted)
                    }
                }
                Spacer(minLength: 6)
                Image(systemName: question.multi ? (selected ? "checkmark.circle.fill" : "circle") : "arrow.up.right.circle.fill")
                    .hkFont(15, .medium)
                    .foregroundStyle(emphasized ? palette.accentText : palette.inkMuted)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 9)
            .background(palette.canvas.opacity(palette.isLight ? 0.85 : 0.55), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .strokeBorder(emphasized ? palette.accent.opacity(0.55) : palette.divider, lineWidth: emphasized ? 1.0 : 0.7)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(HakoniwaPressStyle())
        .disabled(disabled)
    }

    private func handleOptionTap(_ option: ChatWidgetOption, for question: ChatWidgetQuestion) {
        guard !disabled else { return }
        HibiHaptics.selection()
        inlineDraft.select(option.value, for: question)
        if !question.multi, let body = inlineDraft.body(for: card) {
            submit(body)
        }
    }

    private func submitBlankOptional() {
        guard !disabled else { return }
        HibiHaptics.selection()
        submit(["value": ""])
    }

    private func submitInlineCustomOrMulti(_ question: ChatWidgetQuestion) {
        guard !disabled, let body = inlineDraft.body(for: card) else { return }
        HibiHaptics.success()
        submit(body)
    }
}

struct ChatQuestionSheet: View {
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss
    let card: ChatPart
    let submit: ([String: Any], String) -> Void
    @State private var index = 0
    @State private var draft = ChatQuestionAnswers()

    init(card: ChatPart, submit: @escaping ([String: Any], String) -> Void) {
        self.card = card
        self.submit = submit
    }

    init(card: ChatPart, submit: @escaping ([String: Any]) -> Void) {
        self.card = card
        self.submit = { body, _ in submit(body) }
    }

    var body: some View {
        let questions = card.widgetQuestions
        let q = questions[min(index, max(0, questions.count - 1))]
        let last = index >= questions.count - 1
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    VStack(alignment: .leading, spacing: 6) {
                        Text(q.prompt)
                            .hkFont(18, .bold)
                            .foregroundStyle(palette.inkPrimary)
                        if let help = q.helpText, !help.isEmpty {
                            Text(help)
                                .hkFont(13.5)
                                .foregroundStyle(palette.inkMuted)
                        }
                        if q.multi {
                            Text("可多选")
                                .hkFont(12, .semibold)
                                .foregroundStyle(palette.accentText)
                        }
                    }

                    VStack(spacing: 8) {
                        ForEach(q.options) { option in
                            let isSelected = draft.values(for: q).contains(option.value)
                            Button {
                                HibiHaptics.selection()
                                draft.select(option.value, for: q)
                            } label: {
                                HStack(spacing: 10) {
                                    VStack(alignment: .leading, spacing: 3) {
                                        Text(option.label)
                                            .hkFont(15, .semibold)
                                            .foregroundStyle(palette.inkPrimary)
                                        if let description = option.description, !description.isEmpty {
                                            Text(description)
                                                .hkFont(12.5)
                                                .foregroundStyle(palette.inkMuted)
                                        }
                                    }
                                    Spacer()
                                    Image(systemName: isSelected ? "checkmark.circle.fill" : "circle")
                                        .hkFont(17, .semibold)
                                        .foregroundStyle(isSelected ? palette.mint : palette.inkMuted.opacity(0.5))
                                }
                                .padding(.horizontal, 14)
                                .padding(.vertical, 12)
                                .background(palette.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                                        .strokeBorder(isSelected ? palette.mint.opacity(0.65) : palette.divider, lineWidth: isSelected ? 1.1 : 0.75)
                                )
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(HakoniwaPressStyle())
                            .accessibilityAddTraits(isSelected ? .isSelected : [])
                        }
                    }

                    if q.allowCustom {
                        TextField(
                            "或者自己填写…",
                            text: Binding(
                                get: { draft.custom[q.id] ?? "" },
                                set: {
                                    draft.custom[q.id] = $0
                                    if !q.multi && !$0.isEmpty { draft.picks[q.id] = nil }
                                }
                            ),
                            axis: .vertical
                        )
                        .lineLimit(1...3)
                        .hkFont(14.5)
                        .foregroundStyle(palette.inkPrimary)
                        .padding(13)
                        .background(palette.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                    }
                }
                .padding(18)
            }
            .scrollDismissesKeyboard(.interactively)
            .hkKeyboardDismissToolbar()
            .background(palette.canvas.ignoresSafeArea())
            .navigationTitle(questions.count > 1 ? "第 \(index + 1) / \(questions.count) 题" : "选择回答")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(index == 0 ? "取消" : "上一题") {
                        if index == 0 { dismiss() } else { index -= 1 }
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(last ? "提交" : "下一题") {
                        if !last {
                            index += 1
                        } else if let body = draft.body(for: card) {
                            HibiHaptics.success()
                            let firstSummary = questions.compactMap { qItem in
                                draft.values(for: qItem).first.map { v in
                                    qItem.options.first(where: { $0.value == v })?.label ?? v
                                }
                            }.joined(separator: " · ")
                            submit(body, firstSummary.isEmpty ? "已回答" : firstSummary)
                        }
                    }
                    .fontWeight(.semibold)
                    .disabled(last ? draft.body(for: card) == nil : (q.required != false && draft.values(for: q).isEmpty))
                }
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .tint(palette.accent)
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
    }
}
