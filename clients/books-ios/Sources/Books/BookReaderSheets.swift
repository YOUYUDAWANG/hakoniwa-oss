import SwiftUI
import UIKit
import UniformTypeIdentifiers

struct ReaderPillPicker<Value: Hashable>: View {
    let values: [Value]
    let selection: Value
    let theme: BookPrefs.Theme
    let label: (Value) -> String
    let onSelect: (Value) -> Void

    var body: some View {
        Picker("", selection: Binding(get: { selection }, set: onSelect)) {
            ForEach(values, id: \.self) { item in
                Text(label(item)).tag(item)
            }
        }
        .labelsHidden()
        .pickerStyle(.segmented)
        .environment(\.colorScheme, theme.isDark ? .dark : .light)
        .frame(minHeight: 44)
    }
}

/// 目录、书签与本书划线（纯粹阅读导航，认知观察移入书房设置）。
struct ReaderContentsSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Bindable var session: BookReaderSession
    var onGo: (String) -> Void
    var onEdit: (BookHighlight) -> Void
    @State private var tab: Tab = .toc
    @Environment(\.colorScheme) private var colorScheme

    enum Tab: String, CaseIterable, Identifiable {
        case toc, bookmarks, notes
        var id: String { rawValue }
    }

    private var theme: BookPrefs.Theme { session.prefs.theme.resolved(colorScheme) }

    var body: some View {
        VStack(spacing: 0) {
            ReaderPillPicker(values: Tab.allCases, selection: tab, theme: theme, label: { t in
                switch t {
                case .toc: "目录"
                case .bookmarks: "书签"
                case .notes: session.highlights.isEmpty ? "划线" : "划线 \(session.highlights.count)"
                }
            }) { tab = $0 }
            .padding(.horizontal, 20)
            .padding(.top, 18)
            .padding(.bottom, 10)

            if tab == .bookmarks {
                bookmarkList
            } else {
                sectionList
            }
        }
        .foregroundStyle(theme.ink)
        .background(theme.paper.ignoresSafeArea())
    }

    private var sectionList: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    if tab == .toc { tocList } else { notesList }
                }
                .padding(.horizontal, 20)
                .padding(.bottom, 24)
            }
            .onChange(of: tab, initial: true) {
                if tab == .toc, let cur = session.toc.first(where: { $0.href == session.tocHref }) {
                    proxy.scrollTo(cur.id, anchor: .center)
                }
            }
        }
    }

    private var bookmarkList: some View {
        List {
            if session.bookmarks.isEmpty {
                Text("还没有书签")
                    .foregroundStyle(.secondary)
                    .listRowBackground(theme.paper)
            }
            ForEach(session.bookmarks.sorted { $0.fraction < $1.fraction }) { mark in
                Button { onGo(mark.cfi) } label: {
                    VStack(alignment: .leading, spacing: 5) {
                        Text([mark.chapterTitle, bookPercent(mark.fraction)].filter { !$0.isEmpty }.joined(separator: " · "))
                            .font(.subheadline.weight(.medium))
                        if !mark.excerpt.isEmpty {
                            Text(mark.excerpt)
                                .font(.footnote)
                                .lineLimit(2)
                                .opacity(0.65)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .listRowBackground(theme.paper)
                .swipeActions { removeBookmarkButton(mark) }
                .contextMenu { removeBookmarkButton(mark) }
            }
        }
        .listStyle(.plain)
        .scrollContentBackground(.hidden)
    }

    private func removeBookmarkButton(_ mark: BookBookmark) -> some View {
        Button(role: .destructive) {
            Task { await session.removeBookmarks([mark.id]) }
        } label: {
            Label("删除书签", systemImage: "trash")
        }
        .disabled(session.bookmarkBusy)
    }

    @ViewBuilder
    private var tocList: some View {
        if session.toc.isEmpty {
            Text("这本书没有目录。")
                .font(.system(size: 14))
                .opacity(0.55)
                .padding(.top, 24)
        }
        ForEach(session.toc) { t in
            let current = !t.href.isEmpty && t.href == session.tocHref
            Button {
                onGo(t.href)
            } label: {
                HStack(spacing: 8) {
                    if current {
                        Circle().fill(theme.accent).frame(width: 6, height: 6)
                    }
                    Text(t.label)
                        .font(.system(size: 15, weight: current ? .semibold : .regular))
                        .foregroundStyle(current ? theme.ink : theme.ink.opacity(0.80))
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(.leading, CGFloat(t.depth) * 16)
                .padding(.vertical, 12)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .id(t.id)
            Rectangle().fill(theme.hairline).frame(height: 0.5)
        }
    }

    @ViewBuilder
    private var notesList: some View {
        if session.highlights.isEmpty {
            Text("长按选中文字，就能划线、写想法。")
                .font(.system(size: 14))
                .opacity(0.55)
                .padding(.top, 24)
        }
        ForEach(session.highlights) { h in
            Button {
                onGo(h.cfi)
            } label: {
                HStack(alignment: .top, spacing: 12) {
                    RoundedRectangle(cornerRadius: 1.5)
                        .fill(BookHighlightPalette.color(h.color))
                        .frame(width: 3)
                    VStack(alignment: .leading, spacing: 5) {
                        Text(h.quote)
                            .font(.system(size: 15))
                            .lineLimit(4)
                            .multilineTextAlignment(.leading)
                        if !h.note.isEmpty {
                            Text(h.note)
                                .font(.system(size: 13.5))
                                .opacity(0.7)
                                .lineLimit(3)
                        }
                        Text([h.chapterTitle, String((h.createdAt ?? "").prefix(10))].filter { !$0.isEmpty }.joined(separator: " · "))
                            .font(.system(size: 11.5).monospacedDigit())
                            .opacity(0.45)
                    }
                    Spacer(minLength: 0)
                }
                .padding(.vertical, 12)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .contextMenu {
                Button { onEdit(h) } label: { Label("写想法", systemImage: "square.and.pencil") }
                Button(role: .destructive) { Task { await session.remove(h) } } label: { Label("删除划线", systemImage: "trash") }
            }
            Rectangle().fill(theme.hairline).frame(height: 0.5)
        }
    }
}

struct ReaderSearchSheet: View {
    @Bindable var session: BookReaderSession
    var onGo: (ReaderSearchHit, Int) -> Void
    @Environment(\.dismiss) private var dismiss
    @Environment(\.colorScheme) private var colorScheme
    @FocusState private var focused: Bool
    @State private var query = ""
    @State private var jumped = false

    private var theme: BookPrefs.Theme { session.prefs.theme.resolved(colorScheme) }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                HStack {
                    Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
                    TextField("输入关键词", text: $query)
                        .focused($focused)
                        .autocorrectionDisabled()
                        .textInputAutocapitalization(.never)
                        .submitLabel(.search)
                        .onSubmit { focused = false }
                    if session.searching {
                        ProgressView().controlSize(.mini)
                    } else if !session.searchHits.isEmpty {
                        Text("\(session.searchHits.count) 处")
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.secondary)
                    }
                    if !query.isEmpty {
                        Button { query = "" } label: {
                            Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary)
                        }
                        .accessibilityLabel("清除关键词")
                    }
                }
                .padding(12)
                .background(theme.ink.opacity(0.07), in: Capsule())
                .padding(.horizontal, 18)
                .padding(.vertical, 8)
                if session.searching && session.searchHits.isEmpty {
                    Spacer()
                    ProgressView()
                    Spacer()
                } else if session.searchFailed || (session.searchHits.isEmpty && !query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty) {
                    Spacer()
                    Text(session.searchFailed ? "搜索失败" : "没有匹配的文字")
                        .foregroundStyle(.secondary)
                    Spacer()
                } else {
                    List(Array(session.searchHits.enumerated()), id: \.element.id) { idx, hit in
                        Button {
                            jumped = true
                            onGo(hit, idx)
                        } label: {
                            VStack(alignment: .leading, spacing: 5) {
                                HStack {
                                    if !hit.chapterTitle.isEmpty {
                                        Text(hit.chapterTitle)
                                            .font(.footnote)
                                            .opacity(0.62)
                                            .lineLimit(1)
                                    }
                                    Spacer()
                                    if session.activeSearchHitIndex == idx {
                                        Text("当前")
                                            .font(.caption2.weight(.semibold))
                                            .foregroundStyle(theme.accent)
                                    }
                                }
                                Text(excerpt(hit))
                                    .font(.subheadline)
                                    .multilineTextAlignment(.leading)
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .listRowBackground(theme.paper)
                    }
                    .listStyle(.plain)
                    .scrollContentBackground(.hidden)
                    .scrollDismissesKeyboard(.interactively)
                }
            }
            .foregroundStyle(theme.ink)
            .background(theme.paper.ignoresSafeArea())
            .navigationTitle("书内搜索")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭", systemImage: "xmark") { dismiss() }
                }
            }
        }
        .onAppear {
            if query.isEmpty && !session.lastSearchQuery.isEmpty {
                query = session.lastSearchQuery
            }
            if session.searchHits.isEmpty { focused = true }
        }
        .task(id: query) {
            let text = query
            if text == session.lastSearchQuery && !session.searchHits.isEmpty { return }
            if !text.isEmpty {
                do { try await Task.sleep(for: .milliseconds(220)) } catch { return }
            }
            session.search(text)
        }
        .onDisappear { if !jumped && session.activeSearchHitIndex == nil { session.clearSearch() } }
    }

    private func excerpt(_ hit: ReaderSearchHit) -> AttributedString {
        var match = AttributedString(hit.excerpt.match)
        match.backgroundColor = .yellow.opacity(0.35)
        return AttributedString(hit.excerpt.pre) + match + AttributedString(hit.excerpt.post)
    }
}

/// Apple Books 质感的外观与排版设置：4 张纸色预览卡 + 字号/亮度 + 字体 + 翻页/滚动 + 折叠「排版微调」。
struct ReaderAppearanceSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Bindable var session: BookReaderSession
    var onBrightnessAdjusted: ((Double) -> Void)? = nil
    @Environment(\.colorScheme) private var colorScheme
    @State private var brightness = 0.5
    @State private var brightnessReady = false
    @State private var customFonts: [BookCustomFont] = BookCustomFontStore.shared.list()
    @State private var showFontImporter = false
    @State private var fontError: String?
    @State private var showFineTune = false

    private var theme: BookPrefs.Theme { session.prefs.theme.resolved(colorScheme) }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                // 1) 四张可视化纸色预览卡
                HStack(spacing: 10) {
                    ForEach(BookPrefs.Theme.allCases, id: \.self) { t in
                        themeSwatchCard(t)
                    }
                }

                // 2) 字号步进 + 亮度滑杆（无卡片套娃框）
                VStack(spacing: 12) {
                    HStack(spacing: 10) {
                        fontStepButton("A−", size: 15, disabled: session.prefs.font <= BookPrefs.fontRange.lowerBound) {
                            session.updatePrefs { $0.font = max(BookPrefs.fontRange.lowerBound, $0.font - BookPrefs.fontStep) }
                        }
                        Spacer(minLength: 4)
                        Button {
                            if session.prefs.font != 100 {
                                HibiHaptics.light()
                                session.updatePrefs { $0.font = 100 }
                            }
                        } label: {
                            Text("\(session.prefs.font)%")
                                .font(.system(size: 14, weight: .semibold).monospacedDigit())
                                .foregroundStyle(theme.ink)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("当前字号 \(session.prefs.font)%，轻点恢复默认")
                        Spacer(minLength: 4)
                        fontStepButton("A+", size: 18, disabled: session.prefs.font >= BookPrefs.fontRange.upperBound) {
                            session.updatePrefs { $0.font = min(BookPrefs.fontRange.upperBound, $0.font + BookPrefs.fontStep) }
                        }
                    }

                    HStack(spacing: 12) {
                        Image(systemName: "sun.min")
                            .font(.system(size: 13))
                            .foregroundStyle(theme.ink.opacity(0.55))
                        Slider(value: $brightness, in: 0...1)
                            .tint(theme.accent)
                            .accessibilityLabel("屏幕亮度")
                        Image(systemName: "sun.max")
                            .font(.system(size: 15))
                            .foregroundStyle(theme.ink.opacity(0.65))
                    }
                }

                hairlineDivider

                // 3) 常用字体 + 翻页/滚动切换
                VStack(alignment: .leading, spacing: 12) {
                    optionRow("字体") {
                        pillChoice(\.face, BookPrefs.Face.allCases) { $0.label }
                    }
                    optionRow("自选字体") {
                        HStack(spacing: 6) {
                            Menu {
                                Button("跟随上方字形") {
                                    session.updatePrefs { $0.customFont = "" }
                                }
                                if !customFonts.isEmpty { Divider() }
                                ForEach(customFonts) { f in
                                    Button {
                                        session.updatePrefs { $0.customFont = f.fileName }
                                    } label: {
                                        Label(f.displayName, systemImage: session.prefs.customFont == f.fileName ? "checkmark" : "")
                                    }
                                }
                                Divider()
                                Button("导入字体文件 (.ttf / .otf)…") {
                                    showFontImporter = true
                                }
                            } label: {
                                HStack {
                                    Text(session.prefs.customFont.isEmpty
                                         ? (customFonts.isEmpty ? "导入字体…" : "系统预设")
                                         : (session.prefs.customFont as NSString).deletingPathExtension)
                                        .font(.system(size: 13, weight: .medium))
                                        .lineLimit(1)
                                    Spacer()
                                    Image(systemName: "chevron.up.chevron.down")
                                        .font(.system(size: 11))
                                        .opacity(0.55)
                                }
                                .padding(.horizontal, 10)
                                .frame(height: 34)
                                .background(theme.ink.opacity(theme.isDark ? 0.11 : 0.06), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
                            }
                            if !session.prefs.customFont.isEmpty {
                                Button {
                                    session.updatePrefs { $0.customFont = "" }
                                } label: {
                                    Image(systemName: "xmark.circle.fill")
                                        .font(.system(size: 16))
                                        .foregroundStyle(theme.ink.opacity(0.45))
                                }
                                .buttonStyle(.plain)
                                .accessibilityLabel("恢复预设字体")
                            }
                        }
                    }
                    optionRow("翻阅方式") {
                        pillChoice(\.flow, BookPrefs.Flow.allCases) { $0 == .paginated ? "翻页" : "滚动" }
                    }
                }

                // 4) 仅日文书显示振假名 / 注音样式 / 生词提示
                if session.isJapaneseBook {
                    hairlineDivider
                    VStack(alignment: .leading, spacing: 12) {
                        optionRow("生词提示") {
                            pillChoice(\.aidMode, BookPrefs.AidMode.allCases) { $0 == .adaptive ? "开启" : "关闭" }
                        }
                        if session.prefs.aidMode != .off {
                            optionRow("振假名") {
                                pillChoice(\.furiganaMode, BookPrefs.FuriganaMode.allCases) {
                                    switch $0 { case .smart: "按需"; case .all: "全注"; case .off: "关闭" }
                                }
                            }
                            if session.prefs.furiganaMode != .off {
                                optionRow("注音样式") {
                                    pillChoice(\.furiganaStyle, BookPrefs.FuriganaStyle.allCases) { $0.label }
                                }
                            }
                        }
                    }
                }

                hairlineDivider

                // 5) 排版微调折叠区
                DisclosureGroup(isExpanded: $showFineTune) {
                    VStack(alignment: .leading, spacing: 12) {
                        optionRow("行距") {
                            pillChoice(\.lineHeight, BookPrefs.lineHeights) { [1.5: "紧凑", 1.75: "适中", 2.0: "宽松"][$0] ?? "" }
                        }
                        optionRow("字距") {
                            pillChoice(\.letterSpacing, BookPrefs.SpacingScale.allCases) { [.tight: "紧", .normal: "标准", .wide: "宽"][$0] ?? "" }
                        }
                        optionRow("段距") {
                            pillChoice(\.paraSpacing, BookPrefs.SpacingScale.allCases) { [.tight: "紧", .normal: "适中", .wide: "宽"][$0] ?? "" }
                        }
                        optionRow("页边距") {
                            pillChoice(\.margin, BookPrefs.Margin.allCases) { [.narrow: "窄", .medium: "适中", .wide: "宽"][$0] ?? "" }
                        }
                        if session.prefs.flow == .paginated {
                            optionRow("翻页动效") {
                                pillChoice(\.pageTransition, BookPrefs.PageTransition.allCases) { $0.label }
                            }
                        }
                        if session.bookHasVertical || session.vertical || session.prefs.writingMode == .horizontal {
                            optionRow("排版方向") {
                                pillChoice(\.writingMode, BookPrefs.WritingMode.allCases) { $0 == .auto ? "原书竖排" : "横排" }
                            }
                        }
                        if session.prefs.flow == .paginated {
                            optionRow("翻页方向") {
                                pillChoice(\.turnMode, BookPrefs.TurnMode.allCases) { $0 == .book ? "跟随书本" : "总是左开" }
                            }
                        }
                        optionRow("查词手势") {
                            pillChoice(\.tapLookup, BookPrefs.TapLookupMode.allCases) { $0 == .double ? "双击查词" : "单点查词" }
                        }
                    }
                    .padding(.top, 12)
                } label: {
                    Text("排版微调")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(theme.ink)
                }
                .tint(theme.ink.opacity(0.6))
            }
            .padding(.horizontal, 20)
            .padding(.top, 22)
            .padding(.bottom, 28)
        }
        .foregroundStyle(theme.ink)
        .background(theme.paper.ignoresSafeArea())
        .onAppear {
            brightness = Double(UIScreen.main.brightness)
            brightnessReady = true
            customFonts = BookCustomFontStore.shared.list()
        }
        .onChange(of: brightness) { _, value in
            guard brightnessReady else { return }
            UIScreen.main.brightness = CGFloat(value)
            onBrightnessAdjusted?(value)
        }
        .fileImporter(
            isPresented: $showFontImporter,
            allowedContentTypes: [UTType.font, UTType(filenameExtension: "ttf"), UTType(filenameExtension: "otf"), UTType(filenameExtension: "woff2")].compactMap { $0 }
        ) { result in
            do {
                let imported = try BookCustomFontStore.shared.importFont(from: try result.get())
                customFonts = BookCustomFontStore.shared.list()
                session.updatePrefs { $0.customFont = imported.fileName }
                HibiHaptics.success()
            } catch {
                fontError = error.localizedDescription
            }
        }
        .alert("字体导入失败", isPresented: Binding(get: { fontError != nil }, set: { if !$0 { fontError = nil } })) {
            Button("好", role: .cancel) {}
        } message: {
            Text(fontError ?? "")
        }
    }

    private func themeSwatchCard(_ item: BookPrefs.Theme) -> some View {
        let selected = (session.prefs.theme == item)
        return Button {
            HibiHaptics.selection()
            session.updatePrefs { $0.theme = item }
        } label: {
            VStack(spacing: 6) {
                ZStack {
                    if item == .auto {
                        HStack(spacing: 0) {
                            BookPrefs.Theme.paper.paper
                            BookPrefs.Theme.night.paper
                        }
                        HStack(spacing: 0) {
                            Text("A")
                                .font(.system(size: 19, weight: .medium, design: .serif))
                                .foregroundStyle(BookPrefs.Theme.paper.ink)
                                .frame(maxWidth: .infinity)
                            Text("a")
                                .font(.system(size: 19, weight: .medium, design: .serif))
                                .foregroundStyle(BookPrefs.Theme.night.ink)
                                .frame(maxWidth: .infinity)
                        }
                    } else {
                        item.paper
                        Text("Aa")
                            .font(.system(size: 20, weight: .medium, design: .serif))
                            .foregroundStyle(item.ink)
                    }
                }
                .frame(height: 52)
                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .strokeBorder(selected ? theme.accent : theme.hairline, lineWidth: selected ? 2 : 0.75)
                )
                .shadow(color: .black.opacity(selected ? 0.12 : 0.04), radius: selected ? 6 : 2, x: 0, y: 1.5)

                Text(item.label)
                    .font(.system(size: 12, weight: selected ? .semibold : .regular))
                    .foregroundStyle(selected ? theme.accent : theme.ink.opacity(0.72))
            }
            .frame(maxWidth: .infinity)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func fontStepButton(_ title: String, size: CGFloat, disabled: Bool, action: @escaping () -> Void) -> some View {
        Button {
            HibiHaptics.light()
            action()
        } label: {
            Text(title)
                .font(.system(size: size, weight: .medium, design: .serif))
                .foregroundStyle(theme.ink.opacity(disabled ? 0.30 : 0.92))
                .frame(maxWidth: .infinity)
                .frame(height: 38)
                .background(theme.ink.opacity(theme.isDark ? 0.11 : 0.06), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        }
        .buttonStyle(.plain)
        .disabled(disabled)
    }

    private var hairlineDivider: some View {
        Rectangle().fill(theme.hairline).frame(height: 0.5)
    }

    private func optionRow<Content: View>(_ label: String, @ViewBuilder content: () -> Content) -> some View {
        HStack(spacing: 10) {
            Text(label)
                .font(.system(size: 13))
                .foregroundStyle(theme.ink.opacity(0.68))
                .frame(width: 58, alignment: .leading)
            content()
        }
    }

    private func pillChoice<Value: Hashable>(
        _ key: WritableKeyPath<BookPrefs, Value>, _ values: [Value], labels: @escaping (Value) -> String
    ) -> some View {
        ReaderPillPicker(
            values: values,
            selection: session.prefs[keyPath: key],
            theme: theme,
            label: labels
        ) { value in
            session.updatePrefs { $0[keyPath: key] = value }
        }
    }
}

/// 一条划线的想法、颜色与删除。
struct HighlightNoteSheet: View {
    @Bindable var session: BookReaderSession
    let highlight: BookHighlight
    var onAsk: (String, String) -> Void
    @Environment(\.dismiss) private var dismiss
    @Environment(\.colorScheme) private var colorScheme
    @State private var note: String = ""
    @State private var color: String = "amber"
    @State private var confirmingDelete = false
    @FocusState private var focused: Bool

    private var theme: BookPrefs.Theme { session.prefs.theme.resolved(colorScheme) }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                HStack(alignment: .top, spacing: 12) {
                    RoundedRectangle(cornerRadius: 1.5)
                        .fill(BookHighlightPalette.color(color))
                        .frame(width: 3)
                    Text(highlight.quote)
                        .font(.system(size: 15))
                        .lineLimit(6)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .fixedSize(horizontal: false, vertical: true)
                TextField("写下这一刻的想法…", text: $note, axis: .vertical)
                    .font(.system(size: 15))
                    .lineLimit(3...8)
                    .focused($focused)
                    .padding(12)
                    .background(theme.cardSurface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(theme.hairline, lineWidth: 0.5))
                HStack(spacing: 10) {
                    ForEach(BookHighlight.colors, id: \.self) { c in
                        Button {
                            HibiHaptics.selection()
                            color = c
                            Task { await session.recolor(highlight, color: c) }
                        } label: {
                            Circle()
                                .fill(BookHighlightPalette.color(c))
                                .frame(width: 24, height: 24)
                                .overlay(Circle().strokeBorder(theme.ink.opacity(color == c ? 0.8 : 0), lineWidth: 2).padding(-4))
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("换成\(c)")
                    }
                    Spacer()
                    Button("问小夏") { onAsk(highlight.quote, highlight.chapterTitle) }
                        .font(.system(size: 14.5, weight: .medium))
                        .buttonStyle(.plain)
                        .opacity(0.75)
                }
                HStack(spacing: 10) {
                    Button(role: .destructive) {
                        HibiHaptics.warning()
                        confirmingDelete = true
                    } label: {
                        Text("删除划线")
                            .font(.system(size: 14.5, weight: .medium))
                            .foregroundStyle(BookHighlightPalette.color("rose"))
                            .frame(maxWidth: .infinity)
                            .frame(height: 44)
                            .background(BookHighlightPalette.color("rose").opacity(theme.isDark ? 0.16 : 0.10), in: Capsule())
                    }
                    .buttonStyle(.plain)
                    Button {
                        Task {
                            await session.saveNote(highlight, note: note)
                            HibiHaptics.success()
                            dismiss()
                        }
                    } label: {
                        Text("保存")
                            .font(.system(size: 14.5, weight: .semibold))
                            .foregroundStyle(theme.paper)
                            .frame(maxWidth: .infinity)
                            .frame(height: 44)
                            .background(theme.ink, in: Capsule())
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 22)
            .padding(.top, 26)
            .padding(.bottom, 24)
        }
        .scrollDismissesKeyboard(.interactively)
        .foregroundStyle(theme.ink)
        .background(theme.paper.ignoresSafeArea())
        .preferredColorScheme(theme.isDark ? .dark : .light)
        .confirmationDialog("删除这条划线和想法？", isPresented: $confirmingDelete, titleVisibility: .visible) {
            Button("删除划线", role: .destructive) {
                Task {
                    await session.remove(highlight)
                    dismiss()
                }
            }
            Button("取消", role: .cancel) {}
        }
        .onAppear {
            note = highlight.note
            color = highlight.color
            if highlight.note.isEmpty { focused = true }
        }
    }
}

/// 独立语言学习与阅读观察页（已从目录抽屉剥离至书房设置）。
struct ReaderCognitionProfileSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss
    @State private var profile: BookProfileSummary?
    @State private var loading = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                if loading && profile == nil {
                    ProgressView().frame(maxWidth: .infinity).padding(.top, 48)
                } else if let p = profile {
                    VStack(alignment: .leading, spacing: 12) {
                        Text("跨语言词汇观察")
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(ShuxiTheme.primary)
                        HStack(spacing: 12) {
                            profileStat("\(p.languages.ja.trackedWords)", "日语追踪")
                            profileStat("\(p.languages.ja.kanjiKnownReadingGapCount)", "待补读音")
                            profileStat("\(p.languages.ja.userLocked.count)", "已记住")
                            profileStat("\(p.languages.en.trackedWords + p.languages.zh.trackedWords)", "英/中追踪")
                        }
                        if !p.languages.en.note.isEmpty {
                            Text(p.languages.en.note)
                                .font(.footnote)
                                .foregroundStyle(ShuxiTheme.secondary)
                        }
                    }

                    if !p.calibration.isEmpty {
                        Rectangle().fill(ShuxiTheme.hairline).frame(height: 0.5)
                        VStack(alignment: .leading, spacing: 10) {
                            Text("可选读音校准")
                                .font(.subheadline.weight(.semibold))
                            ForEach(p.calibration) { item in
                                VStack(alignment: .leading, spacing: 8) {
                                    Text(item.question.isEmpty ? "\(item.lemma)（\(item.reading)）" : item.question)
                                        .font(.footnote)
                                    ScrollView(.horizontal, showsIndicators: false) {
                                        HStack(spacing: 7) {
                                            ForEach(item.choices) { ch in
                                                Button(ch.label) {
                                                    Task {
                                                        _ = await life.sendBookCognitionFeedback(
                                                            kind: ch.action,
                                                            lang: item.lang,
                                                            targetKind: item.targetKind,
                                                            targetKey: item.lemma,
                                                            bookId: 0,
                                                            chapter: 0,
                                                            quote: item.lemma,
                                                            detail: "设置内校准",
                                                            reading: item.reading
                                                        )
                                                        await loadProfile()
                                                    }
                                                }
                                                .font(.caption.weight(.medium))
                                                .foregroundStyle(ShuxiTheme.primary)
                                                .padding(.horizontal, 11)
                                                .frame(height: 28)
                                                .background(ShuxiTheme.surfaceSubtle, in: Capsule())
                                                .buttonStyle(.plain)
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }

                    if !p.languages.ja.userLocked.isEmpty {
                        Rectangle().fill(ShuxiTheme.hairline).frame(height: 0.5)
                        VStack(alignment: .leading, spacing: 6) {
                            Text("已记住的读法").font(.subheadline.weight(.semibold))
                            ForEach(p.languages.ja.userLocked) { item in
                                Text(item.note.isEmpty ? item.lemma : "\(item.lemma) — \(item.note)")
                                    .font(.footnote)
                                    .foregroundStyle(ShuxiTheme.secondary)
                            }
                        }
                    }

                    if !p.concepts.isEmpty {
                        Rectangle().fill(ShuxiTheme.hairline).frame(height: 0.5)
                        VStack(alignment: .leading, spacing: 8) {
                            Text("阅读核心概念").font(.subheadline.weight(.semibold))
                            ForEach(p.concepts.prefix(10)) { c in
                                HStack {
                                    Text(c.label).font(.footnote.weight(.medium))
                                    Spacer()
                                    Text(conceptTierLabel(c.tier))
                                        .font(.caption)
                                        .foregroundStyle(ShuxiTheme.secondary)
                                }
                            }
                        }
                    }
                } else {
                    Text("暂时连不上服务器，离线阅读不受影响。")
                        .font(.footnote)
                        .foregroundStyle(ShuxiTheme.secondary)
                        .padding(.top, 24)
                }
            }
            .padding(20)
        }
        .background(ShuxiTheme.canvas.ignoresSafeArea())
        .navigationTitle("语言学习与阅读观察")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .confirmationAction) { Button("完成") { dismiss() } }
        }
        .task { await loadProfile() }
    }

    private func loadProfile() async {
        loading = true
        defer { loading = false }
        profile = await life.fetchBookCognitiveProfile(lang: "ja")
    }

    private func profileStat(_ value: String, _ label: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(value).font(.title3.weight(.bold).monospacedDigit()).foregroundStyle(ShuxiTheme.primary)
            Text(label).font(.caption2).foregroundStyle(ShuxiTheme.tertiary)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func conceptTierLabel(_ tier: String) -> String {
        switch tier {
        case "deep": "已深通"
        case "core_known_nuance_needed": "通核心·重辨析"
        case "partial": "待深化"
        case "misconception": "待澄清"
        default: "未展开"
        }
    }
}

/// 清爽的阅读精解卡：释义 + 语境精解 + 记想法 + 问小夏，AI 纠错与认识论标签收进折叠「更多」。
struct ReaderExplainSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss
    @Environment(\.colorScheme) private var colorScheme
    @Bindable var session: BookReaderSession
    let quote: String
    let chapter: String
    let initialEntry: BookLookupEntry?
    var pIdx: Int? = nil
    var sentence: String = ""
    var paragraph: String = ""
    var isWordLookup: Bool = false
    var onSystemDict: ((String) -> Void)? = nil
    var onAskNijika: (String, String) -> Void

    @State private var depth = 1
    @State private var entry: BookLookupEntry?
    @State private var loadingDeep = false
    @State private var loadError = false
    @State private var noteText = ""
    @State private var epistemicRole = "user_view"
    @State private var showThoughtBox = false
    @State private var showMoreOptions = false
    @State private var showCorrectBox = false
    @State private var correctionKind = "already_known"
    @State private var correctionDetail = ""
    @State private var notice = ""

    private var theme: BookPrefs.Theme { session.prefs.theme.resolved(colorScheme) }

    private var metaLine: String {
        guard let ent = entry else { return "" }
        let r = (!ent.reading.isEmpty && ent.reading != ent.surface) ? ent.reading : ""
        return [r, ent.pos, ent.jlpt].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    private var showReadingChip: Bool {
        guard let ent = entry else { return false }
        return ent.lang == "ja" && !ent.reading.isEmpty && ent.reading != ent.surface && ent.targetKind == "lexicon"
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                HStack(alignment: .firstTextBaseline) {
                    Text(entry?.surface.isEmpty == false ? entry!.surface : String(quote.prefix(36)))
                        .font(.title3.weight(.semibold))
                    Spacer()
                    Button {
                        HibiHaptics.light()
                        dismiss()
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(theme.ink.opacity(0.6))
                            .frame(width: 28, height: 28)
                            .background(theme.ink.opacity(0.08), in: Circle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("关闭精解")
                }

                if !metaLine.isEmpty {
                    Text(metaLine)
                        .font(.subheadline)
                        .foregroundStyle(theme.ink.opacity(0.60))
                        .padding(.top, -8)
                }

                ReaderPillPicker(values: [1, 2, 3], selection: depth, theme: theme, label: { d in
                    switch d {
                    case 1: "释义"
                    case 2: "语境精解"
                    default: "背景深读"
                    }
                }) { d in
                    depth = d
                    Task { await upgradeIfNeeded(d) }
                }

                if let ent = entry {
                    VStack(alignment: .leading, spacing: 10) {
                        if !ent.l1.isEmpty {
                            Text(ent.l1)
                                .font(.system(size: 16, weight: .semibold))
                                .lineSpacing(4)
                        }
                        if depth == 1 && ent.senses.count > 1 {
                            VStack(alignment: .leading, spacing: 5) {
                                ForEach(Array(ent.senses.prefix(4).enumerated()), id: \.offset) { idx, s in
                                    Text("\(idx + 1). \(s)")
                                        .font(.system(size: 14))
                                        .foregroundStyle(theme.ink.opacity(0.72))
                                }
                            }
                        }
                        if depth >= 2 && !ent.l2.isEmpty {
                            Text(ent.l2)
                                .font(.system(size: 15))
                                .lineSpacing(4)
                        }
                        if depth >= 3 && !ent.l3.isEmpty {
                            Text(ent.l3)
                                .font(.system(size: 14.5))
                                .foregroundStyle(theme.ink.opacity(0.78))
                                .lineSpacing(4)
                        }
                        if depth >= 3 && !ent.l4.isEmpty {
                            Text(ent.l4)
                                .font(.system(size: 14.5))
                                .lineSpacing(4)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                } else if loadError {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("当前暂时无法获取语境精解。")
                            .font(.subheadline)
                            .foregroundStyle(theme.ink.opacity(0.62))
                        Button("重试") {
                            Task { await upgradeIfNeeded(max(depth, 2), force: true) }
                        }
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(theme.accent)
                        .buttonStyle(.plain)
                    }
                } else {
                    ProgressView().frame(maxWidth: .infinity).padding(.vertical, 16)
                }

                if loadingDeep { ProgressView().controlSize(.small) }
                if !notice.isEmpty {
                    Text(notice)
                        .font(.footnote)
                        .foregroundStyle(theme.accent)
                }

                Rectangle().fill(theme.hairline).frame(height: 0.5)

                // 核心清爽操作栏：记想法 / 读音我会 / 系统词典 / 问小夏
                HStack(spacing: 8) {
                    Button {
                        withAnimation(.easeOut(duration: 0.16)) { showThoughtBox.toggle() }
                    } label: {
                        Label("记想法", systemImage: "square.and.pencil")
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(showThoughtBox ? theme.paper : theme.ink)
                            .padding(.horizontal, 14)
                            .frame(height: 36)
                            .background(showThoughtBox ? theme.ink : theme.ink.opacity(0.08), in: Capsule())
                    }
                    .buttonStyle(.plain)

                    if showReadingChip {
                        feedbackChip("读音我会", kind: "known_reading")
                    }

                    if let onSystemDict {
                        Button("系统词典") {
                            let w = entry?.surface.isEmpty == false ? entry!.surface : quote
                            onSystemDict(w)
                        }
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(theme.ink)
                        .padding(.horizontal, 13)
                        .frame(height: 36)
                        .background(theme.ink.opacity(0.08), in: Capsule())
                        .buttonStyle(.plain)
                    }

                    Spacer(minLength: 0)
                }

                if showThoughtBox {
                    VStack(alignment: .leading, spacing: 10) {
                        TextField("写下这一刻的想法…", text: $noteText, axis: .vertical)
                            .font(.subheadline)
                            .lineLimit(2...5)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 9)
                            .background(theme.ink.opacity(theme.isDark ? 0.08 : 0.05), in: RoundedRectangle(cornerRadius: 10, style: .continuous))

                        Button("保存想法") {
                            Task {
                                let ent = entry
                                let ok = await life.sendBookCognitionFeedback(
                                    kind: "save_thought", lang: ent?.lang ?? "ja",
                                    targetKind: ent?.targetKind ?? "lexicon", targetKey: ent?.targetKey ?? quote,
                                    bookId: session.book.id, chapter: session.currentChapterIndex,
                                    quote: quote, detail: noteText, epistemicRole: epistemicRole, chapterTitle: chapter
                                )
                                notice = ok ? "已保存这条阅读想法" : "暂时离线"
                                if ok { showThoughtBox = false; noteText = "" }
                            }
                        }
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(theme.paper)
                        .padding(.horizontal, 18)
                        .frame(height: 36)
                        .background(theme.ink, in: Capsule())
                        .buttonStyle(.plain)
                        .disabled(noteText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }
                }

                Button {
                    dismiss()
                    onAskNijika(quote, chapter)
                } label: {
                    Label("与小夏聊聊这段", systemImage: "bubble.left.and.text.bubble.right")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(theme.paper)
                        .frame(maxWidth: .infinity)
                        .frame(height: 44)
                        .background(theme.ink, in: Capsule())
                }
                .buttonStyle(.plain)

                // 次级折叠「更多」：AI 纠错、认识论标签与反馈
                DisclosureGroup("更多", isExpanded: $showMoreOptions) {
                    VStack(alignment: .leading, spacing: 12) {
                        HStack(spacing: 8) {
                            feedbackChip("已掌握（少标）", kind: "mastered_less")
                            feedbackChip("避开误读", kind: "misread_caught")
                            Button("纠正解释") {
                                showCorrectBox.toggle()
                            }
                            .font(.caption.weight(.medium))
                            .foregroundStyle(showCorrectBox ? theme.paper : theme.ink)
                            .padding(.horizontal, 11)
                            .frame(height: 30)
                            .background(showCorrectBox ? theme.ink : theme.ink.opacity(0.08), in: Capsule())
                            .buttonStyle(.plain)
                        }

                        if showThoughtBox {
                            VStack(alignment: .leading, spacing: 6) {
                                Text("想法归属")
                                    .font(.caption)
                                    .foregroundStyle(theme.ink.opacity(0.6))
                                ReaderPillPicker(
                                    values: ["user_view", "author_view", "character_view", "speculation"],
                                    selection: epistemicRole,
                                    theme: theme,
                                    label: { r in
                                        switch r {
                                        case "author_view": "作者"
                                        case "character_view": "人物"
                                        case "speculation": "推测"
                                        default: "我的"
                                        }
                                    }
                                ) { epistemicRole = $0 }
                            }
                        }

                        if showCorrectBox {
                            VStack(alignment: .leading, spacing: 10) {
                                ReaderPillPicker(
                                    values: ["already_known", "wrong_explanation"],
                                    selection: correctionKind,
                                    theme: theme,
                                    label: { $0 == "wrong_explanation" ? "释义有误" : "其实我懂" }
                                ) { correctionKind = $0 }
                                TextField("补充说明（选填）", text: $correctionDetail)
                                    .font(.subheadline)
                                    .padding(.horizontal, 12)
                                    .frame(height: 36)
                                    .background(theme.ink.opacity(theme.isDark ? 0.08 : 0.05), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
                                Button("提交反馈") {
                                    Task {
                                        let ent = entry
                                        let ok = await life.sendBookCognitionFeedback(
                                            kind: "correct_ai",
                                            lang: ent?.lang ?? (session.isJapaneseBook ? "ja" : "zh"),
                                            targetKind: ent?.targetKind ?? "lexicon",
                                            targetKey: ent?.targetKey ?? (ent?.surface.isEmpty == false ? ent!.surface : quote),
                                            bookId: session.book.id,
                                            chapter: session.currentChapterIndex,
                                            quote: quote,
                                            detail: correctionDetail.isEmpty ? "本人纠正" : correctionDetail,
                                            reading: ent?.reading ?? "",
                                            correctionKind: correctionKind
                                        )
                                        notice = ok ? "已收到你的纠偏" : "保存失败"
                                        if ok {
                                            showCorrectBox = false
                                            correctionDetail = ""
                                            await session.refreshEnhancement(chapter: session.currentChapterIndex)
                                        }
                                    }
                                }
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(theme.paper)
                                .padding(.horizontal, 14)
                                .frame(height: 32)
                                .background(theme.ink, in: Capsule())
                                .buttonStyle(.plain)
                            }
                        }
                    }
                    .padding(.top, 10)
                }
                .font(.footnote.weight(.medium))
                .foregroundStyle(theme.ink.opacity(0.65))
                .tint(theme.ink.opacity(0.5))
            }
            .padding(20)
        }
        .foregroundStyle(theme.ink)
        .background(theme.paper.ignoresSafeArea())
        .task {
            entry = initialEntry
            if entry == nil {
                let lang = session.enhancement?.language.isEmpty == false ? session.enhancement!.language : (session.isJapaneseBook ? "ja" : "en")
                if isWordLookup {
                    if let offline = BookOfflineDictionary.shared.lookup(surface: quote, lang: lang) {
                        entry = offline
                    }
                    loadingDeep = (entry == nil)
                    if let remote = await life.lookupBookWord(
                        bookId: session.book.id,
                        chapter: session.currentChapterIndex,
                        surface: quote,
                        lang: lang,
                        pIdx: pIdx,
                        sentence: sentence,
                        paragraph: paragraph
                    ), !remote.l1.isEmpty {
                        entry = remote
                    }
                    loadingDeep = false
                }
                if entry == nil {
                    await upgradeIfNeeded(2)
                }
            }
        }
    }

    private func upgradeIfNeeded(_ d: Int, force: Bool = false) async {
        guard force
                || entry == nil
                || (d >= 2 && (entry?.l2.isEmpty ?? true))
                || (d >= 3 && (entry?.l3.isEmpty ?? true))
                || (d == 4 && (entry?.l4.isEmpty ?? true)) else { return }
        loadingDeep = true
        loadError = false
        defer { loadingDeep = false }
        if let fetched = await life.explainBookPassage(
            bookId: session.book.id,
            chapter: session.currentChapterIndex,
            quote: quote,
            depth: d,
            pIdx: pIdx,
            sentence: sentence,
            paragraph: paragraph
        ) {
            entry = fetched
        } else {
            loadError = true
        }
    }

    private func feedbackChip(_ label: String, kind: String) -> some View {
        Button(label) {
            Task {
                let ent = entry
                let targetWord = ent?.surface.isEmpty == false ? ent!.surface : quote
                if kind == "known_reading" {
                    session.controller.stripFurigana(targetWord)
                }
                let ok = await life.sendBookCognitionFeedback(
                    kind: kind, lang: ent?.lang ?? "ja",
                    targetKind: ent?.targetKind ?? "lexicon",
                    targetKey: ent?.targetKey ?? targetWord,
                    bookId: session.book.id, chapter: session.currentChapterIndex,
                    quote: quote, detail: "",
                    reading: ent?.reading ?? ""
                )
                notice = ok ? (kind == "known_reading" ? "已记住读音，本页注音已收起" : "已记录反馈") : "保存失败"
                if ok && kind != "known_reading" { await session.refreshEnhancement(chapter: session.currentChapterIndex) }
            }
        }
        .font(.caption.weight(.medium))
        .foregroundStyle(theme.ink)
        .padding(.horizontal, 12)
        .frame(height: 30)
        .background(theme.ink.opacity(0.08), in: Capsule())
        .buttonStyle(.plain)
    }
}

/// 页内共读Sheet：无需退出当前阅读位置即可直接和虹夏讨论正在看的那一页，并置顶展示当前引用段落与防剧透范围。
struct ReaderCoReadingSheet: View {
    @Environment(\.dismiss) private var dismiss
    let bookId: Int
    let bookTitle: String
    let chapter: String
    let quote: String
    var initialPrefill: String = ""
    var spoilerMode: String = "protect"
    var onClose: () -> Void = {}

    private var spoilerBadge: String {
        switch spoilerMode {
        case "unlocked": "已开放后文"
        case "reread_open": "重读串联"
        default: "严格防剧透"
        }
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                if !quote.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        HStack(spacing: 6) {
                            Image(systemName: "text.quote")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            Text(chapter.isEmpty ? "《\(bookTitle)》" : "《\(bookTitle)》· \(chapter)")
                                .font(.caption.weight(.medium))
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                            Spacer()
                            Text(spoilerBadge)
                                .font(.caption2.weight(.medium))
                                .padding(.horizontal, 7)
                                .padding(.vertical, 2)
                                .background(Color.orange.opacity(0.16), in: Capsule())
                        }
                        Text(quote)
                            .font(.footnote)
                            .lineLimit(3)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .padding(.horizontal, 16)
                    .padding(.vertical, 10)
                    .background(.ultraThinMaterial)
                    Divider()
                }
                ShuxiCoReadingView(
                    bookId: bookId,
                    bookTitle: bookTitle,
                    chapter: chapter,
                    quote: quote,
                    initialPrefill: initialPrefill,
                    spoilerMode: spoilerMode
                )
            }
            .navigationTitle(chapter.isEmpty ? "共读《\(bookTitle)》" : chapter)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("回到书页") { dismiss() }
                }
            }
        }
        .onDisappear { onClose() }
    }
}
