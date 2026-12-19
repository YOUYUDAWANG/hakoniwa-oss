import SwiftUI

/// 原生话题列表浮层：支持原生搜索、左滑归档、右滑改名、已归档恢复，取代全屏汉堡侧边栏。
struct ChatThreadsSheet: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss

    @State private var query = ""
    @State private var showArchived = false
    @State private var archiveCursor: ChatThreadSummary?
    @State private var archiveTask: Task<Void, Never>?
    @State private var archiveFailed = false
    @State private var renaming: ChatThreadSummary?
    @State private var newTitle = ""

    private var displayedThreads: [ChatThreadSummary] {
        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty { return life.sideThreads }
        if let remote = life.threadSearchResults {
            let mainID = life.mainThread?.id
            return remote.filter { $0.id != mainID && $0.pin != "main" }
        }
        return life.sideThreads.filter {
            $0.displayTitle.localizedCaseInsensitiveContains(trimmed)
                || ($0.preview ?? "").localizedCaseInsensitiveContains(trimmed)
        }
    }

    var body: some View {
        NavigationStack {
            List {
                // 1. 主对话
                Section {
                    Button {
                        HibiHaptics.selection()
                        dismiss()
                        Task { await life.openMainThread() }
                    } label: {
                        HStack(spacing: 12) {
                            HakoniwaMark(size: 30, accent: palette.accent)
                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 6) {
                                    Text("虹夏")
                                        .hkFont(16, .semibold)
                                        .foregroundStyle(palette.inkPrimary)
                                    Circle()
                                        .fill((life.her?.online == true) ? palette.mint : palette.inkMuted.opacity(0.4))
                                        .frame(width: 7, height: 7)
                                }
                                Text(life.mainThread?.preview?.isEmpty == false ? (life.mainThread?.preview ?? "") : "主对话")
                                    .hkFont(13)
                                    .foregroundStyle(palette.inkMuted)
                                    .lineLimit(1)
                            }
                            Spacer()
                            if life.isInMainThread {
                                Image(systemName: "checkmark")
                                    .hkFont(13, .semibold)
                                    .foregroundStyle(palette.accentText)
                            }
                        }
                        .padding(.vertical, 4)
                    }
                    .listRowBackground(palette.surface)
                }

                if query.isEmpty && life.owner {
                    Section {
                        SavedChatWorks { dismiss() }
                    }.listRowBackground(palette.surface)
                }
                // 2. 最近话题（左滑归档 / 右滑改名）
                Section(query.isEmpty ? "最近话题" : "搜索结果") {
                    if displayedThreads.isEmpty {
                        Text(query.isEmpty ? "一件事可以单开一条话题" : "没找到匹配的话题")
                            .hkFont(14)
                            .foregroundStyle(palette.inkMuted)
                            .listRowBackground(Color.clear)
                    } else {
                        ForEach(displayedThreads) { thread in
                            let active = life.currentThread?.id == thread.id
                            Button {
                                HibiHaptics.selection()
                                dismiss()
                                Task { await life.openThread(thread.id) }
                            } label: {
                                VStack(alignment: .leading, spacing: 3) {
                                    HStack(spacing: 6) {
                                        if thread.unread {
                                            Circle()
                                                .fill(palette.accent)
                                                .frame(width: 7, height: 7)
                                        }
                                        Text(thread.displayTitle)
                                            .hkFont(15, active ? .semibold : .medium)
                                            .foregroundStyle(palette.inkPrimary)
                                            .lineLimit(1)
                                        Spacer()
                                        if let t = shortTime(thread.updatedAt) {
                                            Text(t)
                                                .hkFont(12, .regular, mono: true)
                                                .foregroundStyle(palette.inkMuted)
                                        }
                                    }
                                    if let preview = thread.preview?.trimmingCharacters(in: .whitespacesAndNewlines),
                                       !preview.isEmpty, preview != thread.displayTitle {
                                        Text(preview)
                                            .hkFont(13)
                                            .foregroundStyle(palette.inkMuted)
                                            .lineLimit(1)
                                    }
                                }
                                .padding(.vertical, 2)
                            }
                            .listRowBackground(palette.surface)
                            .swipeActions(edge: .trailing, allowsFullSwipe: true) {
                                Button(role: .destructive) {
                                    HibiHaptics.light()
                                    Task { await life.archiveThread(thread.id) }
                                } label: {
                                    Label("归档", systemImage: "archivebox")
                                }
                            }
                            .swipeActions(edge: .leading, allowsFullSwipe: false) {
                                Button {
                                    HibiHaptics.light()
                                    newTitle = thread.title
                                    renaming = thread
                                } label: {
                                    Label("改名", systemImage: "pencil")
                                }
                                .tint(Color(red: 0.72, green: 0.44, blue: 0.09))
                            }
                        }
                    }
                }

                // 3. 已归档话题（按需展开）
                Section {
                    DisclosureGroup("已归档话题", isExpanded: $showArchived) {
                        if life.archivedThreads.isEmpty && archiveTask == nil && !archiveFailed {
                            Text(query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "没有归档的话题" : "归档里没有匹配的话题")
                                .hkFont(13.5)
                                .foregroundStyle(palette.inkMuted)
                        } else {
                            ForEach(life.archivedThreads) { thread in
                                HStack {
                                    Button {
                                        dismiss()
                                        Task { await life.openThread(thread.id) }
                                    } label: {
                                        Text(thread.displayTitle)
                                            .hkFont(14.5)
                                            .foregroundStyle(palette.inkSecondary)
                                            .lineLimit(1)
                                    }
                                    Spacer()
                                    Button("恢复") {
                                        HibiHaptics.light()
                                        Task { await life.unarchiveThread(thread.id) }
                                    }
                                    .hkFont(13, .medium)
                                    .foregroundStyle(palette.accentText)
                                    .buttonStyle(.plain)
                                }
                            }
                        }
                        if archiveTask != nil {
                            ProgressView().accessibilityLabel("读取归档中")
                        } else if archiveFailed || archiveCursor != nil {
                            Button(archiveFailed ? "读取失败，点此重试" : "查看更多归档") {
                                refreshArchive(after: archiveCursor)
                            }
                            .buttonStyle(.plain)
                            .foregroundStyle(palette.accentText)
                        }
                    }
                    .listRowBackground(palette.surface)
                    .onChange(of: showArchived) { _, _ in refreshArchive() }
                }
            }
            .listStyle(.insetGrouped)
            .scrollContentBackground(.hidden)
            .scrollDismissesKeyboard(.interactively)
            .hkKeyboardDismissToolbar()
            .background(palette.canvas.ignoresSafeArea())
            .searchable(text: $query, prompt: "搜话题")
            .onChange(of: query) { _, _ in
                if showArchived { refreshArchive() }
            }
            .task(id: query) {
                life.threadSearchResults = nil
                let term = query.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !term.isEmpty else { return }
                do { try await Task.sleep(for: .milliseconds(240)) } catch { return }
                await life.searchThreads(query: term)
            }
            .onDisappear { archiveTask?.cancel() }
            .navigationTitle("话题")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button {
                        HibiHaptics.light()
                        dismiss()
                        Task { await life.startNewThread() }
                    } label: {
                        Image(systemName: "square.and.pencil")
                    }
                    .accessibilityLabel("新开话题")
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") { dismiss() }
                }
            }
            .alert("改话题名字", isPresented: Binding(
                get: { renaming != nil },
                set: { if !$0 { renaming = nil } }
            )) {
                TextField("话题名", text: $newTitle)
                Button("取消", role: .cancel) { renaming = nil }
                Button("保存") {
                    if let target = renaming {
                        let name = newTitle.trimmingCharacters(in: .whitespacesAndNewlines)
                        renaming = nil
                        if !name.isEmpty {
                            Task { await life.renameThread(target.id, title: name) }
                        }
                    }
                }
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .tint(palette.accent)
        .task {
            await life.reloadChatMeta()
        }
    }

    private func refreshArchive(after cursor: ChatThreadSummary? = nil) {
        archiveTask?.cancel()
        archiveTask = nil
        archiveFailed = false
        if cursor == nil {
            archiveCursor = nil
            life.archivedThreads = []
        }
        guard showArchived else { return }
        let term = query.trimmingCharacters(in: .whitespacesAndNewlines)
        archiveTask = Task { @MainActor in
            defer { if !Task.isCancelled { archiveTask = nil } }
            do {
                if cursor == nil, !term.isEmpty { try await Task.sleep(for: .milliseconds(240)) }
                let next = try await life.loadArchivedThreads(query: term, after: cursor)
                if !Task.isCancelled { archiveCursor = next }
            } catch {
                if !Task.isCancelled { archiveFailed = true }
            }
        }
    }

    private func shortTime(_ iso: String?) -> String? {
        guard let iso, iso.count >= 10 else { return nil }
        let day = String(iso.prefix(10))
        if day == HakoniwaModel.todayDateString(), iso.count >= 16, let tIdx = iso.firstIndex(of: "T") {
            let s = iso.index(after: tIdx)
            if let e = iso.index(s, offsetBy: 5, limitedBy: iso.endIndex) {
                return String(iso[s..<e])
            }
        }
        return String(day.suffix(5))
    }
}
