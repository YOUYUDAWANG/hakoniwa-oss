import CoreServices
import SwiftUI

/// macOS 原生系统词典查询（《大辞林》《牛津英汉》等系统内置词典，完全离线即时响应）。
enum MacSystemDictionary {
    static func lookup(_ rawTerm: String) -> String? {
        let term = rawTerm.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !term.isEmpty else { return nil }
        let cfTerm = term as CFString
        let range = CFRange(location: 0, length: CFStringGetLength(cfTerm))
        guard let result = DCSCopyTextDefinition(nil, cfTerm, range)?.takeRetainedValue() as String? else {
            return nil
        }
        let cleaned = result.trimmingCharacters(in: .whitespacesAndNewlines)
        return cleaned.isEmpty ? nil : cleaned
    }
}

/// AI 段落上下文解读弹窗（对齐 iOS `/api/books/{id}/explain`，受防剧透边界约束，支持浅层/深层两档解读）。
struct MacPassageExplainTarget: Identifiable {
    let id = UUID()
    let bookId: Int
    let bookTitle: String
    let chapterIndex: Int
    let chapterTitle: String
    let quote: String
    let sentence: String
    let paragraph: String
}

struct MacPassageExplainSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss

    let target: MacPassageExplainTarget
    let spoilerMode: String
    let onHighlight: () -> Void
    let onAskXiaoxia: (String) -> Void

    @State private var depth = 1
    @State private var loading = false
    @State private var entry: BookLookupEntry?
    @State private var errorText: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 12) {
                Label("段落解读", systemImage: "sparkles")
                    .font(.system(size: 17, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.label)

                Picker("", selection: $depth) {
                    Text("词句直解").tag(1)
                    Text("语境深读").tag(2)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .frame(width: 170)

                Spacer()

                Text(spoilerMode == "unlocked" ? "已开放后文" : (spoilerMode == "reread_open" ? "重读串联" : "防剧透保护中"))
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(MacShuxiTheme.labelTertiary)

                Button("关闭") { dismiss() }
                    .keyboardShortcut(.cancelAction)
            }
            .padding(.horizontal, 22)
            .padding(.top, 18)
            .padding(.bottom, 12)

            Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)

            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    HStack(alignment: .top, spacing: 10) {
                        RoundedRectangle(cornerRadius: 1.5)
                            .fill(MacShuxiTheme.accentAdaptive)
                            .frame(width: 3)
                        Text(target.quote)
                            .font(.system(size: 14.5, design: .serif))
                            .foregroundStyle(MacShuxiTheme.label)
                            .lineSpacing(5)
                            .fixedSize(horizontal: false, vertical: true)
                    }

                    Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)

                    if loading {
                        HStack(spacing: 10) {
                            ProgressView().controlSize(.small)
                            Text(depth == 1 ? "正在结合上下文梳理词句…" : "正在分析语境、人物潜台词与修辞…")
                                .font(.system(size: 13))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                        }
                        .padding(.vertical, 28)
                    } else if let entry {
                        VStack(alignment: .leading, spacing: 12) {
                            if !entry.l1WithoutReadingPrefix.isEmpty {
                                Text(entry.l1WithoutReadingPrefix)
                                    .font(.system(size: 14.5, weight: .medium))
                                    .foregroundStyle(MacShuxiTheme.label)
                                    .lineSpacing(5)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            if !entry.l2.isEmpty {
                                Text(entry.l2)
                                    .font(.system(size: 13.5))
                                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                                    .lineSpacing(5)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            if !entry.senses.isEmpty {
                                VStack(alignment: .leading, spacing: 6) {
                                    Text("要点拆解")
                                        .font(.system(size: 11.5, weight: .semibold))
                                        .foregroundStyle(MacShuxiTheme.labelTertiary)
                                    ForEach(Array(entry.senses.enumerated()), id: \.offset) { _, s in
                                        Text("· \(s)")
                                            .font(.system(size: 13))
                                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                                            .lineSpacing(3)
                                            .fixedSize(horizontal: false, vertical: true)
                                    }
                                }
                            }
                        }
                    } else if let errorText {
                        VStack(alignment: .leading, spacing: 8) {
                            Text(errorText)
                                .font(.system(size: 13))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                            Button("重试") { Task { await load() } }
                        }
                        .padding(.vertical, 16)
                    }
                }
                .padding(22)
            }

            Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)

            HStack(spacing: 10) {
                Button {
                    onHighlight()
                    dismiss()
                } label: {
                    Label("划线收句", systemImage: "highlighter")
                        .font(.system(size: 12.5, weight: .medium))
                }
                Spacer()
                Button {
                    let summary = entry?.l1WithoutReadingPrefix ?? ""
                    let prefill = summary.isEmpty
                        ? "我在读《\(target.bookTitle)》「\(target.chapterTitle)」，这段有点在意：\n「\(String(target.quote.prefix(260)))」"
                        : "我在读《\(target.bookTitle)》「\(target.chapterTitle)」，刚看过这段的解读，想继续和你深聊：\n「\(String(target.quote.prefix(220)))」"
                    dismiss()
                    onAskXiaoxia(prefill)
                } label: {
                    Label("问小夏深聊", systemImage: "bubble.left")
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(MacShuxiTheme.primaryButtonFg)
                        .padding(.horizontal, 14)
                        .frame(height: 30)
                        .background(MacShuxiTheme.primaryButtonBg, in: Capsule())
                }
                .buttonStyle(MacShuxiPressStyle())
            }
            .padding(.horizontal, 22)
            .padding(.vertical, 12)
        }
        .frame(width: 520, height: 470)
        .background(MacShuxiTheme.canvas)
        .task(id: depth) {
            await load()
        }
    }

    private func load() async {
        loading = true
        errorText = nil
        defer { loading = false }
        if let res = await life.explainBookPassage(
            bookId: target.bookId,
            chapter: target.chapterIndex,
            quote: target.quote,
            depth: depth,
            sentence: target.sentence,
            paragraph: target.paragraph
        ) {
            entry = res
        } else {
            errorText = life.client == nil ? "离线状态下无法请求 AI 段落解读，可联网后重试。" : "暂时没能拿到段落解读，请稍后重试。"
        }
    }
}
