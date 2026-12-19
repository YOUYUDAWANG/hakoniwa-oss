import SwiftUI

/// 自定义发音词典管理面板（对齐 iOS `ReaderTTSPronunciationsSheet`：原词 -> 读音，仅本书/全局，立即生效）。
struct MacTTSPronunciationsSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss
    @Bindable var player: BookTTSPlayer

    @State private var sourceText = ""
    @State private var readingText = ""
    @State private var scope = "book"
    @State private var saving = false
    @State private var errorText: String?

    private var activeBookId: Int? { player.activeBook?.id }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("自定义发音词典")
                    .font(.system(size: 18, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.label)
                Spacer()
                Button("完成") { dismiss() }
                    .keyboardShortcut(.cancelAction)
            }
            .padding(.horizontal, 22)
            .padding(.top, 18)
            .padding(.bottom, 12)

            Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)

            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack(spacing: 8) {
                            TextField("原词（如人名 / 专有名词）", text: $sourceText)
                                .textFieldStyle(.plain)
                                .font(.system(size: 13))
                                .padding(.horizontal, 10)
                                .frame(height: 32)
                                .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                            Image(systemName: "arrow.right")
                                .font(.system(size: 11, weight: .semibold))
                                .foregroundStyle(MacShuxiTheme.labelTertiary)
                            TextField("读音（假名 / 拼音）", text: $readingText)
                                .textFieldStyle(.plain)
                                .font(.system(size: 13))
                                .padding(.horizontal, 10)
                                .frame(height: 32)
                                .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                                .onSubmit { Task { await addRule() } }
                        }

                        HStack(spacing: 10) {
                            Picker("", selection: $scope) {
                                Text("仅本书").tag("book")
                                Text("全部书籍").tag("global")
                            }
                            .pickerStyle(.segmented)
                            .labelsHidden()
                            .frame(width: 170)
                            .disabled(activeBookId == nil)

                            Spacer()

                            Button {
                                Task { await addRule() }
                            } label: {
                                Text(saving ? "保存中…" : "添加规则")
                                    .font(.system(size: 12.5, weight: .semibold))
                                    .foregroundStyle(MacShuxiTheme.primaryButtonFg)
                                    .padding(.horizontal, 16)
                                    .frame(height: 28)
                                    .background(MacShuxiTheme.primaryButtonBg, in: Capsule())
                            }
                            .buttonStyle(MacShuxiPressStyle())
                            .disabled(saving || sourceText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || readingText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                        }

                        if let errorText {
                            Text(errorText)
                                .font(.system(size: 12))
                                .foregroundStyle(MacShuxiTheme.rose)
                        }
                    }

                    if life.books.ttsPronunciations.isEmpty {
                        Text("还没有纠音规则。听书时遇到易读错的人名或生僻词，点「纠音」即可只改听书发音、不动原文排版。")
                            .font(.system(size: 12.5))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                            .padding(.vertical, 16)
                    } else {
                        VStack(spacing: 0) {
                            ForEach(Array(life.books.ttsPronunciations.enumerated()), id: \.element.id) { idx, rule in
                                if idx > 0 { Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5) }
                                HStack(spacing: 10) {
                                    VStack(alignment: .leading, spacing: 2) {
                                        HStack(spacing: 6) {
                                            Text(rule.source)
                                                .font(.system(size: 14, weight: .semibold))
                                                .foregroundStyle(MacShuxiTheme.label)
                                            Image(systemName: "arrow.right")
                                                .font(.system(size: 10, weight: .semibold))
                                                .foregroundStyle(MacShuxiTheme.labelTertiary)
                                            Text(rule.reading)
                                                .font(.system(size: 14, weight: .medium))
                                                .foregroundStyle(MacShuxiTheme.accentAdaptive)
                                        }
                                        Text(rule.scope == "book" ? "仅本书" : "全部书籍")
                                            .font(.system(size: 11))
                                            .foregroundStyle(MacShuxiTheme.labelTertiary)
                                    }
                                    Spacer()
                                    Button {
                                        Task {
                                            if await life.deleteTTSPronunciation(ruleId: rule.id, bookId: activeBookId) {
                                                player.onPronunciationDictionaryChanged()
                                            }
                                        }
                                    } label: {
                                        Image(systemName: "trash")
                                            .font(.system(size: 12.5))
                                            .foregroundStyle(MacShuxiTheme.labelTertiary)
                                    }
                                    .buttonStyle(.plain)
                                    .help("删除规则")
                                }
                                .padding(.vertical, 10)
                            }
                        }
                    }
                }
                .padding(22)
            }
        }
        .frame(width: 480, height: 460)
        .background(MacShuxiTheme.canvas)
        .task {
            if activeBookId == nil { scope = "global" }
            _ = await life.fetchTTSPronunciations(bookId: activeBookId)
        }
    }

    private func addRule() async {
        let src = sourceText.trimmingCharacters(in: .whitespacesAndNewlines)
        let rd = readingText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !src.isEmpty, !rd.isEmpty else { return }
        saving = true
        errorText = nil
        let res = await life.saveTTSPronunciation(
            source: src,
            reading: rd,
            scope: activeBookId == nil ? "global" : scope,
            bookId: activeBookId,
            lang: player.currentBookLangCode
        )
        saving = false
        if res.ok {
            sourceText = ""
            readingText = ""
            player.onPronunciationDictionaryChanged()
        } else {
            errorText = res.error ?? "保存失败"
        }
    }
}

/// 广播剧单句快捷纠音弹窗（对齐 iOS `ReaderTTSPronunciationQuickSheet`）。
struct MacTTSPronunciationQuickSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss

    let initialSource: String
    let bookId: Int
    let lang: String
    @Bindable var player: BookTTSPlayer

    @State private var sourceText = ""
    @State private var readingText = ""
    @State private var scope = "book"
    @State private var saving = false
    @State private var errorText: String?
    @FocusState private var readingFocused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Text("快捷纠音")
                    .font(.system(size: 17, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.label)
                Spacer()
                Button("取消") { dismiss() }
                Button {
                    Task { await save() }
                } label: {
                    Text(saving ? "保存中…" : "保存并生效")
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(MacShuxiTheme.primaryButtonFg)
                        .padding(.horizontal, 14)
                        .frame(height: 28)
                        .background(MacShuxiTheme.primaryButtonBg, in: Capsule())
                }
                .buttonStyle(MacShuxiPressStyle())
                .disabled(saving || sourceText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || readingText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }

            Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)

            VStack(alignment: .leading, spacing: 6) {
                Text("原词")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                TextField("原词", text: $sourceText)
                    .textFieldStyle(.roundedBorder)
            }

            VStack(alignment: .leading, spacing: 6) {
                Text("听书读音（仅影响朗读，不改动书页原文）")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                TextField(lang == "ja" ? "填写假名（如 しののめ）" : "填写期望读音", text: $readingText)
                    .textFieldStyle(.roundedBorder)
                    .focused($readingFocused)
                    .onSubmit { Task { await save() } }
            }

            Picker("生效范围", selection: $scope) {
                Text("仅本书").tag("book")
                Text("全部书籍").tag("global")
            }
            .pickerStyle(.segmented)
            .frame(width: 200)

            if let errorText {
                Text(errorText)
                    .font(.system(size: 12))
                    .foregroundStyle(MacShuxiTheme.rose)
            }

            Spacer(minLength: 0)
        }
        .padding(22)
        .frame(width: 430, height: 290)
        .background(MacShuxiTheme.canvas)
        .onAppear {
            sourceText = initialSource
            readingFocused = true
        }
    }

    private func save() async {
        let src = sourceText.trimmingCharacters(in: .whitespacesAndNewlines)
        let rd = readingText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !src.isEmpty, !rd.isEmpty else { return }
        saving = true
        errorText = nil
        let res = await life.saveTTSPronunciation(
            source: src,
            reading: rd,
            scope: scope,
            bookId: bookId,
            lang: lang
        )
        saving = false
        if res.ok {
            player.onPronunciationDictionaryChanged()
            life.showNotice("已添加纠音「\(src) → \(rd)」")
            dismiss()
        } else {
            errorText = res.error ?? "保存失败"
        }
    }
}
