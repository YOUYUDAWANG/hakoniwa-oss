import PDFKit
import SwiftUI

struct PDFMatch: Sendable {
    let page: Int
    let range: NSRange

    /// 直接复用内存中的 PDFDocument 异步检索，避免每次点上/下一个都从磁盘重新解析整份 PDF。
    @MainActor
    static func find(in doc: PDFDocument, query: String, start: Int, previous: NSRange?, backward: Bool) async -> PDFMatch? {
        let n = doc.pageCount
        guard n > 0, !query.isEmpty else { return nil }
        for offset in 0...n {
            if Task.isCancelled { return nil }
            let i = (start + (backward ? -offset : offset) + n) % n
            guard let text = doc.page(at: i)?.string as NSString? else { continue }
            var span = NSRange(location: 0, length: text.length)
            if offset == 0, let previous, NSMaxRange(previous) <= text.length {
                span = backward
                    ? NSRange(location: 0, length: previous.location)
                    : NSRange(location: NSMaxRange(previous), length: text.length - NSMaxRange(previous))
            }
            let r = text.range(of: query, options: backward ? [.caseInsensitive, .backwards] : .caseInsensitive, range: span)
            if r.location != NSNotFound { return PDFMatch(page: i, range: r) }
            if offset > 0 && offset % 16 == 0 { await Task.yield() }
        }
        return nil
    }

    nonisolated static func find(_ url: URL, _ query: String, _ start: Int, _ previous: NSRange?, _ backward: Bool) async -> PDFMatch? {
        guard let doc = PDFDocument(url: url), doc.pageCount > 0 else { return nil }
        let n = doc.pageCount
        for offset in 0...n {
            if Task.isCancelled { return nil }
            let i = (start + (backward ? -offset : offset) + n) % n
            guard let text = doc.page(at: i)?.string as NSString? else { continue }
            var span = NSRange(location: 0, length: text.length)
            if offset == 0, let previous, NSMaxRange(previous) <= text.length {
                span = backward
                    ? NSRange(location: 0, length: previous.location)
                    : NSRange(location: NSMaxRange(previous), length: text.length - NSMaxRange(previous))
            }
            let r = text.range(of: query, options: backward ? [.caseInsensitive, .backwards] : .caseInsensitive, range: span)
            if r.location != NSNotFound { return PDFMatch(page: i, range: r) }
        }
        return nil
    }
}

struct PDFCanvas: UIViewRepresentable {
    let viewer: PDFView
    let document: PDFDocument
    let initial: Int
    var horizontal: Bool = false
    var rtl: Bool = false
    var onSingleTap: (() -> Void)? = nil

    func makeCoordinator() -> Coordinator { Coordinator(onSingleTap: onSingleTap) }

    func makeUIView(context: Context) -> PDFView {
        if viewer.document !== document {
            viewer.displayMode = horizontal ? .singlePage : .singlePageContinuous
            viewer.displayDirection = horizontal ? .horizontal : .vertical
            viewer.displaysRTL = rtl
            viewer.usePageViewController(horizontal)
            viewer.document = document
            viewer.autoScales = true
            viewer.backgroundColor = .clear
            if let dest = document.page(at: max(0, initial - 1)) { viewer.go(to: dest) }
        }
        if context.coordinator.tapRecognizer == nil {
            let single = UITapGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.handleTap(_:)))
            single.numberOfTapsRequired = 1
            single.cancelsTouchesInView = false
            single.delegate = context.coordinator
            // 避开 PDFView 内部双击缩放，绝不因双击放大连闪两次工具栏
            for gr in viewer.gestureRecognizers ?? [] {
                if let tap = gr as? UITapGestureRecognizer, tap.numberOfTapsRequired == 2 {
                    single.require(toFail: tap)
                }
            }
            for sub in viewer.subviews {
                for gr in sub.gestureRecognizers ?? [] {
                    if let tap = gr as? UITapGestureRecognizer, tap.numberOfTapsRequired == 2 {
                        single.require(toFail: tap)
                    }
                }
            }
            viewer.addGestureRecognizer(single)
            context.coordinator.tapRecognizer = single
        }
        return viewer
    }

    func updateUIView(_ view: PDFView, context: Context) {
        context.coordinator.onSingleTap = onSingleTap
        if view.displaysRTL != rtl { view.displaysRTL = rtl }
    }

    final class Coordinator: NSObject, UIGestureRecognizerDelegate {
        var onSingleTap: (() -> Void)?
        weak var tapRecognizer: UITapGestureRecognizer?
        init(onSingleTap: (() -> Void)?) { self.onSingleTap = onSingleTap }

        @objc func handleTap(_ gr: UITapGestureRecognizer) {
            guard gr.state == .ended else { return }
            onSingleTap?()
        }

        func gestureRecognizer(_ gestureRecognizer: UIGestureRecognizer, shouldRecognizeSimultaneouslyWith otherGestureRecognizer: UIGestureRecognizer) -> Bool {
            true
        }
    }
}

struct PDFStrip: UIViewRepresentable {
    let viewer: PDFView

    func makeUIView(context: Context) -> PDFThumbnailView {
        let strip = PDFThumbnailView()
        strip.layoutMode = .horizontal
        strip.thumbnailSize = CGSize(width: 32, height: 46)
        strip.pdfView = viewer
        return strip
    }

    func updateUIView(_ view: PDFThumbnailView, context: Context) {}
}

struct PDFIndex: View {
    let document: PDFDocument
    let marks: [BookBookmark]
    let highlights: [BookHighlight]
    let current: Int
    let go: (Int) -> Void
    let editHighlight: (BookHighlight) -> Void
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            List {
                Section("书签") {
                    if marks.isEmpty { Text("还没有书签").foregroundStyle(.secondary) }
                    ForEach(marks.sorted { $0.fraction < $1.fraction }) { mark in
                        if let n = Int(mark.cfi.dropFirst(4)) { row(mark.chapterTitle.isEmpty ? "第 \(n) 页" : mark.chapterTitle, n) }
                    }
                }
                Section("划线") {
                    if highlights.isEmpty { Text("选中文字就能划线、写想法").foregroundStyle(.secondary) }
                    ForEach(highlights) { hl in
                        let p = BookPDFHelper.pageFromCFI(hl.cfi) ?? 1
                        Button {
                            go(p)
                            dismiss()
                            DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { editHighlight(hl) }
                        } label: {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(hl.quote).font(.subheadline).foregroundStyle(.primary).lineLimit(3)
                                if !hl.note.isEmpty {
                                    Text(hl.note).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                                }
                                Text("第 \(p) 页").font(.caption2).foregroundStyle(.tertiary)
                            }
                        }
                    }
                }
                Section("目录") {
                    if let root = document.outlineRoot, root.numberOfChildren > 0 {
                        branches(root, 0)
                    } else {
                        Text("这份 PDF 没有目录").foregroundStyle(.secondary)
                    }
                }
            }
            .navigationTitle("目录与笔记").navigationBarTitleDisplayMode(.inline)
            .toolbar { Button("完成") { dismiss() } }
        }
    }

    private func row(_ title: String, _ n: Int) -> some View {
        let isCurrent = (n == current)
        return Button { go(n); dismiss() } label: {
            HStack(spacing: 8) {
                if isCurrent {
                    Circle().fill(ShuxiTheme.accent).frame(width: 6, height: 6)
                }
                Text(title)
                    .font(.body.weight(isCurrent ? .semibold : .regular))
                    .foregroundStyle(isCurrent ? ShuxiTheme.accent : .primary)
                Spacer()
                Text("\(n)")
                    .font(.subheadline.monospacedDigit())
                    .foregroundStyle(isCurrent ? ShuxiTheme.accent : .secondary)
            }
        }
    }

    private func branches(_ node: PDFOutline, _ depth: Int) -> some View {
        ForEach(0..<node.numberOfChildren, id: \.self) { i in
            if let child = node.child(at: i) {
                if let p = (child.destination ?? (child.action as? PDFActionGoTo)?.destination)?.page {
                    row(child.label ?? "章节", document.index(for: p) + 1).padding(.leading, CGFloat(depth) * 12)
                }
                if child.numberOfChildren > 0 { AnyView(branches(child, depth + 1)) }
            }
        }
    }
}

struct PDFHighlightNoteSheet: View {
    let highlight: BookHighlight
    let onSave: (String, String) async -> Void
    let onDelete: () async -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var note = ""
    @State private var color = "amber"
    @State private var saving = false

    var body: some View {
        NavigationStack {
            Form {
                Section("原文") {
                    Text(highlight.quote).font(.callout).foregroundStyle(.secondary)
                }
                Section("想法") {
                    TextEditor(text: $note).frame(minHeight: 110)
                }
                Section("标记颜色") {
                    HStack(spacing: 16) {
                        ForEach(BookHighlight.colors, id: \.self) { c in
                            let selected = color == c
                            Button {
                                color = c
                            } label: {
                                ZStack {
                                    Circle()
                                        .fill(BookHighlightPalette.color(c))
                                        .frame(width: 26, height: 26)
                                    if selected {
                                        Circle()
                                            .strokeBorder(Color.primary, lineWidth: 2)
                                            .frame(width: 32, height: 32)
                                    }
                                }
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(.vertical, 4)
                }
                Section {
                    Button("删除划线", role: .destructive) {
                        saving = true
                        Task { await onDelete(); dismiss() }
                    }.disabled(saving)
                }
            }
            .navigationTitle("划线想法").navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("取消") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("保存") {
                        saving = true
                        Task { await onSave(note, color); dismiss() }
                    }.disabled(saving)
                }
            }
            .onAppear {
                note = highlight.note
                color = BookHighlight.normalizedColor(highlight.color)
            }
        }
        .presentationDetents([.medium, .large])
    }
}

struct PDFExplainTarget: Identifiable {
    let id = UUID()
    let quote: String
    let page: Int
    let paragraph: String
    let lang: String
}

/// PDF 选词即查与 4 层渐进精解卡片（秒出离线 515k 词典 + 按需深入语境解析 + 问小夏）。
struct PDFExplainSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss
    let book: LibraryBook
    let target: PDFExplainTarget
    let onAskNijika: (String, Int) -> Void

    @State private var depth = 1
    @State private var entry: BookLookupEntry?
    @State private var loadingDeep = false
    @State private var showMore = false
    @State private var notice = ""

    private var metaLine: String {
        guard let ent = entry else { return "" }
        let r = (!ent.reading.isEmpty && ent.reading != ent.surface) ? ent.reading : ""
        return [r, ent.pos, ent.jlpt].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(entry?.surface.isEmpty == false ? entry!.surface : String(target.quote.prefix(36)))
                            .font(.title3.weight(.semibold))
                        if !metaLine.isEmpty {
                            Text(metaLine).font(.subheadline).foregroundStyle(.secondary)
                        }
                    }

                    Rectangle().fill(ShuxiTheme.hairline).frame(height: 0.5)

                    if let ent = entry {
                        VStack(alignment: .leading, spacing: 12) {
                            if !ent.l1.isEmpty {
                                Text(ent.l1)
                                    .font(.system(size: 15.5, weight: .semibold))
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            if ent.senses.count > 1 {
                                VStack(alignment: .leading, spacing: 4) {
                                    ForEach(Array(ent.senses.prefix(4).enumerated()), id: \.offset) { idx, s in
                                        Text("\(idx + 1). \(s)")
                                            .font(.system(size: 13.5))
                                            .foregroundStyle(.secondary)
                                    }
                                }
                            }
                            if !ent.l2.isEmpty {
                                Rectangle().fill(ShuxiTheme.hairline).frame(height: 0.5)
                                Text(ent.l2)
                                    .font(.system(size: 14.5))
                                    .lineSpacing(4)
                                    .fixedSize(horizontal: false, vertical: true)
                            } else if !loadingDeep {
                                Button {
                                    depth = 2
                                    Task { await upgradeIfNeeded(2) }
                                } label: {
                                    Label("结合当前页语境精解", systemImage: "sparkles")
                                        .font(.subheadline.weight(.medium))
                                        .foregroundStyle(ShuxiTheme.accent)
                                }
                                .buttonStyle(.plain)
                            }
                            if depth >= 3 && !ent.l3.isEmpty {
                                Rectangle().fill(ShuxiTheme.hairline).frame(height: 0.5)
                                Text(ent.l3)
                                    .font(.system(size: 14))
                                    .foregroundStyle(.secondary)
                                    .lineSpacing(4)
                            }
                            if depth >= 4 && !ent.l4.isEmpty {
                                Rectangle().fill(ShuxiTheme.hairline).frame(height: 0.5)
                                Text(ent.l4)
                                    .font(.system(size: 14))
                                    .lineSpacing(4)
                            }
                        }
                    }

                    if loadingDeep {
                        HStack(spacing: 8) {
                            ProgressView().controlSize(.small)
                            Text("正在结合当前页解析…")
                                .font(.subheadline)
                                .foregroundStyle(.secondary)
                        }
                        .padding(.vertical, 8)
                    }

                    if !notice.isEmpty {
                        Text(notice).font(.caption).foregroundStyle(ShuxiTheme.accent)
                    }

                    Button {
                        dismiss()
                        onAskNijika(target.quote, target.page)
                    } label: {
                        Label("问小夏", systemImage: "bubble.left.and.text.bubble.right")
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(ShuxiTheme.primaryButtonFg)
                            .frame(maxWidth: .infinity)
                            .frame(height: 44)
                            .background(ShuxiTheme.primaryButtonBg, in: Capsule())
                    }
                    .buttonStyle(.plain)

                    if let ent = entry {
                        Rectangle().fill(ShuxiTheme.hairline).frame(height: 0.5)
                        DisclosureGroup("更多", isExpanded: $showMore) {
                            VStack(alignment: .leading, spacing: 12) {
                                HStack(spacing: 8) {
                                    if depth < 3 {
                                        Button("展开背景概念") {
                                            depth = 3
                                            Task { await upgradeIfNeeded(3) }
                                        }
                                        .font(.caption.weight(.medium))
                                        .foregroundStyle(ShuxiTheme.accent)
                                    }
                                    if depth < 4 {
                                        Button("延伸深思") {
                                            depth = 4
                                            Task { await upgradeIfNeeded(4) }
                                        }
                                        .font(.caption.weight(.medium))
                                        .foregroundStyle(ShuxiTheme.accent)
                                    }
                                }
                                HStack(spacing: 8) {
                                    feedbackChip("读音我会", kind: "known_reading", ent: ent)
                                    feedbackChip("词义懂了", kind: "known_meaning", ent: ent)
                                }
                            }
                            .padding(.top, 8)
                        }
                        .font(.footnote.weight(.medium))
                        .foregroundStyle(.secondary)
                        .tint(.secondary)
                    }
                }
                .padding(20)
            }
            .navigationTitle("第 \(target.page) 页 · 精解").navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("完成") { dismiss() } } }
            .task {
                let isShort = target.quote.count <= 24 && !target.quote.contains(where: { "。！？!?\n".contains($0) })
                if isShort {
                    entry = BookOfflineDictionary.shared.lookup(surface: target.quote, lang: target.lang)
                    loadingDeep = (entry == nil)
                    if let remote = await life.lookupBookWord(
                        bookId: book.id, chapter: max(0, target.page - 1),
                        surface: target.quote, lang: target.lang,
                        sentence: target.quote, paragraph: target.paragraph
                    ), !remote.l1.isEmpty {
                        entry = remote
                    }
                    loadingDeep = false
                }
                if entry == nil {
                    depth = 2
                    await upgradeIfNeeded(2)
                }
            }
        }
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
    }

    private func upgradeIfNeeded(_ d: Int) async {
        guard entry == nil || (d >= 2 && (entry?.l2.isEmpty ?? true)) || (d >= 3 && (entry?.l3.isEmpty ?? true)) || (d == 4 && (entry?.l4.isEmpty ?? true)) else { return }
        loadingDeep = true
        defer { loadingDeep = false }
        if let fetched = await life.explainBookPassage(
            bookId: book.id, chapter: max(0, target.page - 1),
            quote: target.quote, depth: d, paragraph: target.paragraph
        ) {
            entry = fetched
        }
    }

    private func feedbackChip(_ label: String, kind: String, ent: BookLookupEntry) -> some View {
        Button(label) {
            Task {
                let targetWord = ent.surface.isEmpty ? target.quote : ent.surface
                let ok = await life.sendBookCognitionFeedback(
                    kind: kind, lang: ent.lang, targetKind: ent.targetKind,
                    targetKey: ent.targetKey.isEmpty ? targetWord : ent.targetKey,
                    bookId: book.id, chapter: max(0, target.page - 1),
                    quote: target.quote, detail: "", reading: ent.reading
                )
                notice = ok ? "已记住，后续不再重复打扰" : "暂时离线"
            }
        }
        .font(.caption).buttonStyle(.bordered)
    }
}
