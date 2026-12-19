import SwiftUI
import UIKit

// MARK: - 歌词式「本章台本」抽屉（点选任意一句即跳播，当前句支持慢听 / 划线 / 问小夏）

struct SpokenLine: View {
    let player: BookTTSPlayer
    let text: String
    let active: Bool
    let accent: Color

    var body: some View {
        let count = active ? player.spokenCount : 0
        var prefix = AttributedString(text.prefix(count))
        prefix.foregroundColor = accent
        return Text(prefix + AttributedString(text.dropFirst(count)))
    }
}

// MARK: - 自定义发音词典（管理与快速纠音）

struct ReaderTTSPronunciationsSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss
    @Bindable var player: BookTTSPlayer
    let theme: BookPrefs.Theme

    @State private var sourceText = ""
    @State private var readingText = ""
    @State private var scope = "book"
    @State private var saving = false
    @State private var errorText: String?

    private var activeBookId: Int? { player.activeBook?.id }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack(spacing: 8) {
                            TextField("原词（如人名/专有名词）", text: $sourceText)
                                .textInputAutocapitalization(.never)
                                .autocorrectionDisabled()
                                .padding(.horizontal, 12)
                                .frame(height: 38)
                                .background(theme.cardSurface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                                .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).strokeBorder(theme.hairline, lineWidth: 0.5))

                            Image(systemName: "arrow.right")
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundStyle(theme.ink.opacity(0.45))

                            TextField("读音（假名/拼音）", text: $readingText)
                                .textInputAutocapitalization(.never)
                                .autocorrectionDisabled()
                                .padding(.horizontal, 12)
                                .frame(height: 38)
                                .background(theme.cardSurface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                                .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).strokeBorder(theme.hairline, lineWidth: 0.5))
                        }

                        HStack(spacing: 10) {
                            Picker("", selection: $scope) {
                                Text("仅本书").tag("book")
                                Text("全部书籍").tag("global")
                            }
                            .pickerStyle(.segmented)
                            .frame(maxWidth: 180)
                            .disabled(activeBookId == nil)

                            Spacer()

                            Button {
                                Task { await addRule() }
                            } label: {
                                Text(saving ? "保存中…" : "添加")
                                    .font(.system(size: 13.5, weight: .semibold))
                                    .foregroundStyle(theme.paper)
                                    .padding(.horizontal, 18)
                                    .frame(height: 34)
                                    .background(theme.ink, in: Capsule())
                            }
                            .buttonStyle(.plain)
                            .disabled(saving || sourceText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || readingText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                        }

                        if let errorText {
                            Text(errorText)
                                .font(.caption)
                                .foregroundStyle(.red)
                        }
                    }

                    if life.books.ttsPronunciations.isEmpty {
                        Text("还没有纠音规则。阅读时选中易读错的人名或生僻词，点「纠音」即可只改听书发音、不动原文排版。")
                            .font(.footnote)
                            .foregroundStyle(theme.ink.opacity(0.56))
                            .padding(.top, 8)
                    } else {
                        VStack(spacing: 0) {
                            ForEach(Array(life.books.ttsPronunciations.enumerated()), id: \.element.id) { idx, rule in
                                if idx > 0 { Divider().overlay(theme.hairline) }
                                HStack(spacing: 10) {
                                    VStack(alignment: .leading, spacing: 2) {
                                        HStack(spacing: 6) {
                                            Text(rule.source)
                                                .font(.system(size: 14.5, weight: .semibold))
                                            Image(systemName: "arrow.right")
                                                .font(.system(size: 10, weight: .semibold))
                                                .foregroundStyle(theme.ink.opacity(0.38))
                                            Text(rule.reading)
                                                .font(.system(size: 14.5, weight: .medium))
                                                .foregroundStyle(theme.accent)
                                        }
                                        Text(rule.scope == "book" ? "仅本书" : "全部书籍")
                                            .font(.system(size: 11))
                                            .foregroundStyle(theme.ink.opacity(0.48))
                                    }
                                    Spacer()
                                    Button {
                                        HibiHaptics.light()
                                        Task {
                                            if await life.deleteTTSPronunciation(ruleId: rule.id, bookId: activeBookId) {
                                                player.onPronunciationDictionaryChanged()
                                            }
                                        }
                                    } label: {
                                        Image(systemName: "trash")
                                            .font(.system(size: 13))
                                            .foregroundStyle(theme.ink.opacity(0.48))
                                            .frame(width: 32, height: 32)
                                    }
                                    .buttonStyle(.plain)
                                    .accessibilityLabel("删除规则")
                                }
                                .padding(.horizontal, 14)
                                .padding(.vertical, 10)
                            }
                        }
                        .background(theme.cardSurface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                        .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).strokeBorder(theme.hairline, lineWidth: 0.5))
                    }
                }
                .padding(20)
            }
            .foregroundStyle(theme.ink)
            .background(theme.paper.ignoresSafeArea())
            .navigationTitle("自定义发音词典")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") { dismiss() }
                }
            }
            .task {
                if activeBookId == nil { scope = "global" }
                _ = await life.fetchTTSPronunciations(bookId: activeBookId)
            }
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
            HibiHaptics.success()
            sourceText = ""
            readingText = ""
            player.onPronunciationDictionaryChanged()
        } else {
            errorText = res.error ?? "保存失败"
        }
    }
}

struct ReaderTTSPronunciationQuickSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss
    let initialSource: String
    let bookId: Int
    let lang: String
    let theme: BookPrefs.Theme
    @Bindable var player: BookTTSPlayer

    @State private var sourceText = ""
    @State private var readingText = ""
    @State private var scope = "book"
    @State private var saving = false
    @State private var errorText: String?
    @FocusState private var readingFocused: Bool

    var body: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: 14) {
                VStack(alignment: .leading, spacing: 6) {
                    Text("原词")
                        .font(.caption.weight(.medium))
                        .foregroundStyle(theme.ink.opacity(0.58))
                    TextField("原词", text: $sourceText)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .padding(.horizontal, 12)
                        .frame(height: 40)
                        .background(theme.cardSurface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).strokeBorder(theme.hairline, lineWidth: 0.5))
                }

                VStack(alignment: .leading, spacing: 6) {
                    Text("听书读音（仅影响朗读，不改动书页原文）")
                        .font(.caption.weight(.medium))
                        .foregroundStyle(theme.ink.opacity(0.58))
                    TextField(lang == "ja" ? "填写假名（如 しののめ）" : "填写期望读音", text: $readingText)
                        .focused($readingFocused)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .padding(.horizontal, 12)
                        .frame(height: 40)
                        .background(theme.cardSurface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).strokeBorder(theme.hairline, lineWidth: 0.5))
                }

                Picker("生效范围", selection: $scope) {
                    Text("仅本书").tag("book")
                    Text("全部书籍").tag("global")
                }
                .pickerStyle(.segmented)

                if let errorText {
                    Text(errorText)
                        .font(.caption)
                        .foregroundStyle(.red)
                }

                Spacer()
            }
            .padding(20)
            .foregroundStyle(theme.ink)
            .background(theme.paper.ignoresSafeArea())
            .navigationTitle("听书纠音")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(saving ? "保存中…" : "保存") {
                        Task { await save() }
                    }
                    .disabled(saving || sourceText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || readingText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .onAppear {
                sourceText = String(initialSource.trimmingCharacters(in: .whitespacesAndNewlines).prefix(40))
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) { readingFocused = true }
            }
        }
    }

    private func save() async {
        let src = sourceText.trimmingCharacters(in: .whitespacesAndNewlines)
        let rd = readingText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !src.isEmpty, !rd.isEmpty else { return }
        saving = true
        errorText = nil
        let res = await life.saveTTSPronunciation(source: src, reading: rd, scope: scope, bookId: bookId, lang: lang)
        saving = false
        if res.ok {
            HibiHaptics.success()
            player.onPronunciationDictionaryChanged()
            dismiss()
        } else {
            errorText = res.error ?? "保存失败"
        }
    }
}
