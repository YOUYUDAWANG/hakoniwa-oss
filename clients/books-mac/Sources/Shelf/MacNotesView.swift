import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct MacNotesView: View {
    @Environment(ShuxiModel.self) private var life

    private enum Mode: String, CaseIterable, Identifiable {
        case notes = "笔记"
        case stats = "阅读统计"
        var id: String { rawValue }
    }

    @State private var mode: Mode = .notes
    @State private var notes: [BookGlobalNote] = []
    @State private var loadingNotes = false
    @State private var usingOfflineCache = false
    @State private var query = ""
    @State private var selectedColor = ""
    @State private var selectedBookId: Int = 0
    @State private var editingNote: BookGlobalNote?
    @State private var coReadingQuestion: MacReadingQuestion?

    @State private var stats: BookReadingStats?
    @State private var loadingStats = false

    private var availableBooks: [(id: Int, title: String)] {
        var seen = Set<Int>()
        var out: [(Int, String)] = []
        for b in life.books.library where b.id > 0 {
            if seen.insert(b.id).inserted { out.append((b.id, b.displayTitle)) }
        }
        for n in notes where n.bookId > 0 {
            if seen.insert(n.bookId).inserted { out.append((n.bookId, n.bookTitle)) }
        }
        return out
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if mode == .notes {
                filterStrip
                Rectangle()
                    .fill(MacShuxiTheme.hairline)
                    .frame(height: 0.5)
                notesBody
            } else {
                statsBody
            }
        }
        .background(MacShuxiTheme.canvas)
        .navigationTitle(mode == .notes ? "笔记" : "阅读统计")
        .toolbar {
            ToolbarItem(placement: .principal) {
                Picker("", selection: $mode) {
                    ForEach(Mode.allCases) { m in
                        Text(m.rawValue).tag(m)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .frame(width: 176)
            }
            ToolbarItemGroup(placement: .primaryAction) {
                if mode == .notes {
                    Button {
                        Task { await exportMarkdown() }
                    } label: {
                        Label("导出 Markdown", systemImage: "square.and.arrow.up")
                    }
                    .disabled(notes.isEmpty)
                    .help("导出全部筛选笔记为 Markdown")

                    Button {
                        Task { await reloadNotes() }
                    } label: {
                        if loadingNotes { ProgressView().controlSize(.small) }
                        else { Label("刷新", systemImage: "arrow.clockwise") }
                    }
                } else {
                    Button {
                        Task { await reloadStats() }
                    } label: {
                        if loadingStats { ProgressView().controlSize(.small) }
                        else { Label("刷新统计", systemImage: "arrow.clockwise") }
                    }
                }
            }
        }
        .searchable(text: $query, placement: .toolbar, prompt: "搜索笔记、想法或原文")
        .task(id: "\(query)|\(selectedColor)|\(selectedBookId)") {
            if !query.isEmpty {
                try? await Task.sleep(for: .milliseconds(240))
                if Task.isCancelled { return }
            }
            await reloadNotes()
        }
        .task(id: mode) {
            if mode == .stats && stats == nil {
                await reloadStats()
            }
        }
        .sheet(item: $editingNote) { item in
            let hl = BookHighlight(
                id: item.id,
                cfi: item.cfi,
                quote: item.quote,
                note: item.note,
                chapterTitle: item.chapterTitle,
                color: item.color
            )
            MacHighlightEditor(highlight: hl) { newNote, newColor in
                Task {
                    do {
                        _ = try await life.updateBookHighlight(bookId: item.bookId, highlightId: item.id, note: newNote, color: newColor)
                        editingNote = nil
                        life.showNotice("已更新笔记")
                        await reloadNotes()
                    } catch {
                        life.showNotice("保存笔记失败：\(error.localizedDescription)")
                    }
                }
            } onDelete: {
                Task {
                    do {
                        try await life.deleteBookHighlight(bookId: item.bookId, highlightId: item.id)
                        editingNote = nil
                        life.showNotice("已删除划线")
                        await reloadNotes()
                    } catch {
                        life.showNotice("删除划线失败：\(error.localizedDescription)")
                    }
                }
            }
        }
        .sheet(item: $coReadingQuestion) { q in
            MacCoReadingSheet(question: q)
        }
    }

    // MARK: - 轻量单行筛选条（无重复大标题）

    private var filterStrip: some View {
        HStack(spacing: 12) {
            HStack(spacing: 7) {
                colorChip("", label: "全部")
                ForEach(BookHighlight.colors, id: \.self) { color in
                    colorChip(color, label: nil)
                }
            }

            Text(usingOfflineCache ? "离线缓存" : "\(notes.count) 条")
                .font(.system(size: 12).monospacedDigit())
                .foregroundStyle(MacShuxiTheme.labelTertiary)

            Spacer()

            Picker("按书筛选", selection: $selectedBookId) {
                Text("全部书籍").tag(0)
                ForEach(availableBooks, id: \.id) { item in
                    Text(item.title).tag(item.id)
                }
            }
            .labelsHidden()
            .frame(maxWidth: 220)
        }
        .padding(.horizontal, 36)
        .padding(.vertical, 12)
    }

    // MARK: - 笔记列表

    @ViewBuilder
    private var notesBody: some View {
        if loadingNotes && notes.isEmpty {
            HStack(spacing: 10) {
                ProgressView().controlSize(.small)
                Text("正在整理笔记…")
                    .font(.system(size: 13.5))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if notes.isEmpty {
            VStack(spacing: 12) {
                Image(systemName: "highlighter")
                    .font(.system(size: 34, weight: .light))
                    .foregroundStyle(MacShuxiTheme.labelTertiary)
                Text(query.isEmpty && selectedColor.isEmpty && selectedBookId == 0 ? "还没有划线或想法" : "没有匹配的笔记")
                    .font(.system(size: 14))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    ForEach(Array(notes.enumerated()), id: \.element.id) { index, note in
                        noteRow(note)
                        if index < notes.count - 1 {
                            Rectangle()
                                .fill(MacShuxiTheme.hairline)
                                .frame(height: 0.5)
                        }
                    }
                }
                .padding(.horizontal, 36)
                .padding(.vertical, 12)
            }
        }
    }

    // MARK: - 52 周阅读统计

    @ViewBuilder
    private var statsBody: some View {
        if loadingStats && stats == nil {
            HStack(spacing: 10) {
                ProgressView().controlSize(.small)
                Text("正在汇总近一年阅读记录…")
                    .font(.system(size: 13.5))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if let stats {
            MacReadingInsightsView(stats: stats) { bookId in
                life.openBook(id: bookId)
            }
        } else {
            VStack(spacing: 12) {
                Image(systemName: "chart.bar.xaxis")
                    .font(.system(size: 34, weight: .light))
                    .foregroundStyle(MacShuxiTheme.labelTertiary)
                Text("连接箱庭后可查看 52 周阅读热力图与书籍时长")
                    .font(.system(size: 13.5))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                Button("重新加载") {
                    Task { await reloadStats() }
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    private func colorChip(_ color: String, label: String?) -> some View {
        let active = selectedColor == color
        return Button {
            selectedColor = color
        } label: {
            if let label {
                Text(label)
                    .font(.system(size: 11.5, weight: active ? .semibold : .regular))
                    .foregroundStyle(active ? MacShuxiTheme.primaryButtonFg : MacShuxiTheme.labelSecondary)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(active ? MacShuxiTheme.primaryButtonBg : MacShuxiTheme.surfaceSubtle, in: Capsule())
            } else {
                Circle()
                    .fill(MacShuxiTheme.highlight(color))
                    .frame(width: 16, height: 16)
                    .overlay {
                        if active {
                            Circle().strokeBorder(MacShuxiTheme.label, lineWidth: 1.8)
                        }
                    }
            }
        }
        .buttonStyle(.plain)
    }

    @State private var hoveredNoteID: Int?

    private func noteRow(_ note: BookGlobalNote) -> some View {
        let hovered = hoveredNoteID == note.id
        return VStack(alignment: .leading, spacing: 9) {
            HStack(spacing: 8) {
                Text(note.bookTitle)
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.label)
                if !note.chapterTitle.isEmpty {
                    Text("· \(note.chapterTitle)")
                        .font(.system(size: 12))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                        .lineLimit(1)
                }
                Spacer()
                if hovered {
                    HStack(spacing: 6) {
                        hoverIconButton("pencil", help: "编辑想法") {
                            editingNote = note
                        }
                        hoverIconButton("bubble.left", help: "问小夏") {
                            coReadingQuestion = MacReadingQuestion(
                                bookId: note.bookId,
                                bookTitle: note.bookTitle,
                                chapter: note.chapterTitle,
                                quote: note.quote,
                                initialPrefill: "我在重温《\(note.bookTitle)》里的这条划线，想和你聊聊：\n「\(String(note.quote.prefix(240)))」"
                            )
                        }
                        hoverIconButton("arrow.up.right", help: "直达原文") {
                            life.openBook(id: note.bookId, jumpToCFI: note.cfi)
                        }
                    }
                    .transition(.opacity)
                } else {
                    Text(String((note.updatedAt ?? note.createdAt ?? "").prefix(16)).replacingOccurrences(of: "T", with: " "))
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(MacShuxiTheme.labelTertiary)
                }
            }
            .frame(minHeight: 22)

            Button {
                life.openBook(id: note.bookId, jumpToCFI: note.cfi)
            } label: {
                HStack(alignment: .top, spacing: 12) {
                    RoundedRectangle(cornerRadius: 1.5)
                        .fill(MacShuxiTheme.highlight(note.color))
                        .frame(width: 3)

                    VStack(alignment: .leading, spacing: 6) {
                        Text(note.quote)
                            .font(.system(size: 14.5, weight: .regular, design: .serif))
                            .foregroundStyle(MacShuxiTheme.label)
                            .lineSpacing(4)
                            .fixedSize(horizontal: false, vertical: true)
                        if !note.note.isEmpty {
                            Text(note.note)
                                .font(.system(size: 13))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                .lineSpacing(3)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
        }
        .padding(.vertical, 16)
        .animation(.easeOut(duration: 0.14), value: hovered)
        .onHover { isOver in
            hoveredNoteID = isOver ? note.id : (hoveredNoteID == note.id ? nil : hoveredNoteID)
        }
        .contextMenu {
            Button("回到原文", systemImage: "arrow.up.right") {
                life.openBook(id: note.bookId, jumpToCFI: note.cfi)
            }
            Button("编辑想法", systemImage: "pencil") { editingNote = note }
            Button("复制摘录", systemImage: "doc.on.doc") {
                NSPasteboard.general.clearContents()
                NSPasteboard.general.setString(note.quote, forType: .string)
                life.showNotice("已复制摘录")
            }
            Divider()
            Button("删除划线", systemImage: "trash", role: .destructive) {
                Task {
                    do {
                        try await life.deleteBookHighlight(bookId: note.bookId, highlightId: note.id)
                        life.showNotice("已删除划线")
                        await reloadNotes()
                    } catch {
                        life.showNotice("删除划线失败：\(error.localizedDescription)")
                    }
                }
            }
        }
    }

    private func hoverIconButton(_ systemImage: String, help: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: systemImage)
                .font(.system(size: 11.5, weight: .medium))
                .foregroundStyle(MacShuxiTheme.labelSecondary)
                .frame(width: 24, height: 22)
                .background(MacShuxiTheme.surfaceSubtle, in: Capsule())
        }
        .buttonStyle(MacShuxiPressStyle())
        .help(help)
    }

    private func reloadNotes() async {
        loadingNotes = true
        defer { loadingNotes = false }
        let bid = selectedBookId > 0 ? selectedBookId : nil
        if let remote = await life.fetchAllBookNotes(query: query, bookId: bid, color: selectedColor) {
            notes = remote
            usingOfflineCache = false
        } else {
            notes = life.cachedGlobalNotes(query: query, bookId: bid, color: selectedColor)
            usingOfflineCache = true
        }
    }

    private func reloadStats() async {
        loadingStats = true
        defer { loadingStats = false }
        stats = await life.fetchBookReadingStats(days: 365)
    }

    private func exportMarkdown() async {
        let bid = selectedBookId > 0 ? selectedBookId : nil
        let md: String
        if let remote = await life.fetchAllBookNotesMarkdown(query: query, bookId: bid), !remote.isEmpty {
            md = remote
        } else {
            md = notes.map { n in
                var block = "### 《\(n.bookTitle)》\(n.chapterTitle.isEmpty ? "" : " · \(n.chapterTitle)")\n\n> \(n.quote)"
                if !n.note.isEmpty { block += "\n\n\(n.note)" }
                return block
            }.joined(separator: "\n\n---\n\n")
        }
        let panel = NSSavePanel()
        panel.allowedContentTypes = [.plainText]
        panel.nameFieldStringValue = "书箱笔记.md"
        if panel.runModal() == .OK, let dest = panel.url {
            do {
                try md.write(to: dest, atomically: true, encoding: .utf8)
                life.showNotice("已导出笔记到 \(dest.lastPathComponent)")
            } catch {
                life.showNotice("导出失败：\(error.localizedDescription)")
            }
        }
    }
}
