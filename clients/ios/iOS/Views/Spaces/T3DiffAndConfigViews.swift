import PhotosUI
import SwiftUI
import UIKit
import UniformTypeIdentifiers

// MARK: - 原生按文件高亮 Diff 审查页

struct T3DiffReviewSheet: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.dismiss) private var dismiss

    let title: String
    var threadId: String = ""
    var environmentId: String = ""
    var runs: [T3RunSummary] = []
    let git: T3GitSnapshot
    var onRefresh: (() async -> Void)? = nil

    @State private var selectedTurnOrdinal: Int = 0 // 0 = 全部改动，1..N = 指定单轮
    @State private var turnDiffCache: [Int: T3TurnDiffResponse] = [:]
    @State private var loadingTurnDiff = false
    @State private var turnDiffError: String?
    @State private var expandedFiles: Set<String> = []
    @State private var copiedPath: String?

    private var activeDiffFiles: [T3DiffFile] {
        if selectedTurnOrdinal == 0 { return git.diffFiles }
        return turnDiffCache[selectedTurnOrdinal]?.diffFiles ?? []
    }

    private var activeAdditions: Int {
        if selectedTurnOrdinal == 0 { return git.totalAdditions }
        return turnDiffCache[selectedTurnOrdinal]?.totalAdditions ?? 0
    }

    private var activeDeletions: Int {
        if selectedTurnOrdinal == 0 { return git.totalDeletions }
        return turnDiffCache[selectedTurnOrdinal]?.totalDeletions ?? 0
    }

    private var activeExcerpt: String {
        if selectedTurnOrdinal == 0 { return git.diffExcerpt }
        return turnDiffCache[selectedTurnOrdinal]?.diffExcerpt ?? ""
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    summaryHeader

                    if runs.count > 1 && !threadId.isEmpty {
                        turnScopePicker
                    }

                    if loadingTurnDiff {
                        HStack(spacing: 8) {
                            ProgressView().controlSize(.small).tint(palette.inkMuted)
                            Text("加载第 \(selectedTurnOrdinal) 轮改动…")
                                .hkFont(13)
                                .foregroundStyle(palette.inkMuted)
                        }
                        .padding(.vertical, 20)
                    } else if let turnDiffError, selectedTurnOrdinal > 0 {
                        Text(turnDiffError)
                            .hkFont(13.5)
                            .foregroundStyle(palette.coral)
                    } else if !activeDiffFiles.isEmpty {
                        ForEach(activeDiffFiles) { file in
                            diffFileCard(file)
                        }
                    } else if selectedTurnOrdinal > 0 {
                        Text("这一轮没有文件级代码改动。")
                            .hkFont(14)
                            .foregroundStyle(palette.inkMuted)
                            .padding(.vertical, 16)
                    } else if !git.filesChanged.isEmpty {
                        SpaceContentCard(padding: 14) {
                            VStack(alignment: .leading, spacing: 8) {
                                ForEach(git.filesChanged, id: \.self) { path in
                                    Text(path)
                                        .font(.system(size: 12.5, design: .monospaced))
                                        .foregroundStyle(palette.inkPrimary)
                                        .lineLimit(1)
                                        .truncationMode(.middle)
                                }
                            }
                        }
                    }

                    if activeDiffFiles.isEmpty && !activeExcerpt.isEmpty {
                        patchBlock(activeExcerpt)
                    }

                    if selectedTurnOrdinal == 0 && !git.recentCommits.isEmpty {
                        VStack(alignment: .leading, spacing: 8) {
                            Text("最近提交")
                                .hkFont(12.5, .semibold)
                                .foregroundStyle(palette.inkMuted)
                            SpaceContentCard(padding: 12) {
                                VStack(alignment: .leading, spacing: 6) {
                                    ForEach(git.recentCommits, id: \.self) { commit in
                                        Text(commit)
                                            .font(.system(size: 12, design: .monospaced))
                                            .foregroundStyle(palette.inkSecondary)
                                    }
                                }
                            }
                        }
                    }
                }
                .padding(.horizontal, 16)
                .padding(.top, 10)
                .padding(.bottom, 28)
            }
            .refreshable {
                if selectedTurnOrdinal == 0 {
                    await onRefresh?()
                } else {
                    await loadTurnDiff(ordinal: selectedTurnOrdinal, force: true)
                }
            }
            .background(palette.canvas.ignoresSafeArea())
            .navigationTitle("代码改动")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("完成") { dismiss() }
                }
                if activeDiffFiles.count > 1 {
                    ToolbarItem(placement: .primaryAction) {
                        Button(expandedFiles.count == activeDiffFiles.count ? "全部收起" : "全部展开") {
                            HibiHaptics.selection()
                            withAnimation(HakoniwaTheme.snappy) {
                                if expandedFiles.count == activeDiffFiles.count {
                                    expandedFiles.removeAll()
                                } else {
                                    expandedFiles = Set(activeDiffFiles.map(\.id))
                                }
                            }
                        }
                        .hkFont(13.5, .medium)
                    }
                }
            }
            .onAppear {
                if expandedFiles.isEmpty, let first = activeDiffFiles.first {
                    expandedFiles.insert(first.id)
                }
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .tint(palette.accent)
    }

    private var turnScopePicker: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 7) {
                turnChip(ordinal: 0, label: "全部改动")
                ForEach(runs.reversed()) { run in
                    turnChip(ordinal: run.ordinal, label: "第 \(run.ordinal) 轮")
                }
            }
        }
    }

    private func turnChip(ordinal: Int, label: String) -> some View {
        let picked = (selectedTurnOrdinal == ordinal)
        return Button {
            HibiHaptics.selection()
            selectedTurnOrdinal = ordinal
            turnDiffError = nil
            if ordinal > 0 {
                Task { await loadTurnDiff(ordinal: ordinal, force: false) }
            } else if let first = git.diffFiles.first {
                expandedFiles = [first.id]
            }
        } label: {
            Text(label)
                .hkFont(12.5, picked ? .semibold : .medium)
                .foregroundStyle(picked ? palette.inkButtonText : palette.inkSecondary)
                .padding(.horizontal, 11)
                .frame(height: 30)
                .background(picked ? palette.inkButtonFill : palette.surface, in: Capsule())
                .overlay {
                    if !picked {
                        Capsule().strokeBorder(palette.divider, lineWidth: 0.75)
                    }
                }
        }
        .buttonStyle(HakoniwaPressStyle())
    }

    private func loadTurnDiff(ordinal: Int, force: Bool) async {
        if !force, let cached = turnDiffCache[ordinal] {
            expandedFiles = cached.diffFiles.first.map { [$0.id] } ?? []
            return
        }
        loadingTurnDiff = true
        turnDiffError = nil
        do {
            let res = try await life.fetchT3TurnDiff(
                threadId: threadId,
                environmentId: environmentId,
                fromTurn: max(0, ordinal - 1),
                toTurn: ordinal
            )
            turnDiffCache[ordinal] = res
            expandedFiles = res.diffFiles.first.map { [$0.id] } ?? []
        } catch {
            turnDiffError = error.localizedDescription
        }
        loadingTurnDiff = false
    }

    private var summaryHeader: some View {
        let fileCount = selectedTurnOrdinal == 0 ? git.effectiveFileCount : activeDiffFiles.count
        return VStack(alignment: .leading, spacing: 6) {
            Text(title)
                .hkFont(16, .semibold)
                .foregroundStyle(palette.inkPrimary)
                .lineLimit(2)

            HStack(spacing: 10) {
                Text("\(fileCount) 个文件")
                    .hkFont(13, .semibold)
                    .foregroundStyle(palette.inkSecondary)
                if activeAdditions > 0 {
                    Text("+\(activeAdditions)")
                        .hkFont(13, .bold, mono: true)
                        .foregroundStyle(palette.mint)
                }
                if activeDeletions > 0 {
                    Text("-\(activeDeletions)")
                        .hkFont(13, .bold, mono: true)
                        .foregroundStyle(palette.coral)
                }
                Spacer()
                if !git.branch.isEmpty {
                    Text(git.branch)
                        .hkFont(11.5, .regular, mono: true)
                        .foregroundStyle(palette.inkMuted)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
            }
        }
    }

    private func diffFileCard(_ file: T3DiffFile) -> some View {
        let isOpen = expandedFiles.contains(file.id)
        return VStack(alignment: .leading, spacing: 0) {
            Button {
                HibiHaptics.selection()
                withAnimation(HakoniwaTheme.snappy) {
                    if isOpen { expandedFiles.remove(file.id) } else { expandedFiles.insert(file.id) }
                }
            } label: {
                HStack(spacing: 8) {
                    statusTag(file.status)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(file.fileName)
                            .hkFont(14, .semibold, mono: true)
                            .foregroundStyle(palette.inkPrimary)
                            .lineLimit(1)
                        if !file.directoryPath.isEmpty {
                            Text(file.directoryPath)
                                .hkFont(11, .regular, mono: true)
                                .foregroundStyle(palette.inkMuted)
                                .lineLimit(1)
                                .truncationMode(.middle)
                        }
                    }
                    Spacer(minLength: 6)
                    if file.additions > 0 {
                        Text("+\(file.additions)")
                            .hkFont(12, .semibold, mono: true)
                            .foregroundStyle(palette.mint)
                    }
                    if file.deletions > 0 {
                        Text("-\(file.deletions)")
                            .hkFont(12, .semibold, mono: true)
                            .foregroundStyle(palette.coral)
                    }
                    Image(systemName: isOpen ? "chevron.up" : "chevron.down")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(palette.inkMuted)
                }
                .padding(.horizontal, 13)
                .padding(.vertical, 11)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if isOpen && !file.patch.isEmpty {
                SpaceThinRule()
                patchBlock(file.patch)
                HStack {
                    Spacer()
                    Button {
                        UIPasteboard.general.string = file.patch
                        HibiHaptics.light()
                        copiedPath = file.path
                    } label: {
                        Label(copiedPath == file.path ? "已复制" : "复制 Patch", systemImage: copiedPath == file.path ? "checkmark" : "doc.on.doc")
                            .hkFont(12, .medium)
                            .foregroundStyle(palette.inkMuted)
                    }
                    .buttonStyle(.plain)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 7)
                }
            }
        }
        .background(palette.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .strokeBorder(palette.divider, lineWidth: 0.75)
        )
    }

    private func statusTag(_ status: String) -> some View {
        let (letter, color): (String, Color) = switch status.lowercased() {
        case "added": ("A", palette.mint)
        case "deleted": ("D", palette.coral)
        case "renamed": ("R", palette.accentText)
        default: ("M", palette.inkSecondary)
        }
        return Text(letter)
            .hkFont(11, .bold, mono: true)
            .foregroundStyle(color)
            .frame(width: 22, height: 22)
            .background(color.opacity(0.14), in: RoundedRectangle(cornerRadius: 6, style: .continuous))
    }

    private func patchBlock(_ patch: String) -> some View {
        let lines = patch.components(separatedBy: "\n").filter {
            !$0.hasPrefix("diff --git ") && !$0.hasPrefix("index ")
        }
        return ScrollView(.horizontal, showsIndicators: true) {
            VStack(alignment: .leading, spacing: 0) {
                ForEach(Array(lines.prefix(400).enumerated()), id: \.offset) { _, line in
                    Text(line.isEmpty ? " " : line)
                        .font(.system(size: 11.5, design: .monospaced))
                        .foregroundStyle(diffTextColor(line))
                        .padding(.horizontal, 12)
                        .padding(.vertical, 2)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(diffLineBg(line))
                }
            }
            .frame(minWidth: 340, alignment: .leading)
            .padding(.vertical, 6)
        }
        .textSelection(.enabled)
    }

    private func diffTextColor(_ line: String) -> Color {
        if line.hasPrefix("+") && !line.hasPrefix("+++") { return palette.mint }
        if line.hasPrefix("-") && !line.hasPrefix("---") { return palette.coral }
        if line.hasPrefix("@@") { return palette.accentText }
        return palette.inkSecondary
    }

    private func diffLineBg(_ line: String) -> Color {
        let isDark = (colorScheme == .dark)
        if line.hasPrefix("+") && !line.hasPrefix("+++") { return palette.mint.opacity(isDark ? 0.18 : 0.11) }
        if line.hasPrefix("-") && !line.hasPrefix("---") { return palette.coral.opacity(isDark ? 0.18 : 0.11) }
        if line.hasPrefix("@@") { return palette.accent.opacity(isDark ? 0.15 : 0.08) }
        return .clear
    }
}

// MARK: - 原生模型与思考档位选择器

struct T3ModelConfigSheet: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss

    let environmentId: String
    let currentProvider: String
    let currentModel: String
    let currentOptions: [String: String]
    var allowAutoDefault: Bool = false
    var onApply: (String, String, [String: String]) -> Void

    @State private var providers: [T3CapabilityProvider] = []
    @State private var loading = true
    @State private var query = ""
    @State private var pickedProvider: String = ""
    @State private var pickedModel: String = ""
    @State private var pickedOptions: [String: String] = [:]

    private var selectedModelSpec: T3CapabilityModel? {
        providers
            .first(where: { $0.id == pickedProvider })?
            .models.first(where: { $0.id == pickedModel })
    }

    private var filteredProviders: [T3CapabilityProvider] {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !q.isEmpty else { return providers }
        return providers.compactMap { p in
            let hits = p.models.filter {
                $0.id.lowercased().contains(q) || $0.label.lowercased().contains(q) || p.label.lowercased().contains(q)
            }
            return hits.isEmpty ? nil : T3CapabilityProvider(id: p.id, label: p.label, driver: p.driver, models: hits)
        }
    }

    var body: some View {
        NavigationStack {
            List {
                if allowAutoDefault {
                    Section {
                        let isAuto = pickedProvider.isEmpty && pickedModel.isEmpty
                        Button {
                            HibiHaptics.selection()
                            pickedProvider = ""
                            pickedModel = ""
                            pickedOptions = [:]
                            onApply("", "", [:])
                            dismiss()
                        } label: {
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("自动顺位")
                                        .hkFont(15, isAuto ? .semibold : .medium)
                                        .foregroundStyle(palette.inkPrimary)
                                    Text("按当前设备可用配额自动挑选主力模型")
                                        .hkFont(12)
                                        .foregroundStyle(palette.inkMuted)
                                }
                                Spacer()
                                if isAuto {
                                    Image(systemName: "checkmark")
                                        .font(.system(size: 14, weight: .semibold))
                                        .foregroundStyle(palette.accentText)
                                } else {
                                    Text("还原")
                                        .hkFont(13, .medium)
                                        .foregroundStyle(palette.accentText)
                                }
                            }
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                }

                if let spec = selectedModelSpec, !spec.options.isEmpty {
                    Section("参数与思考档位") {
                        ForEach(spec.options) { opt in
                            VStack(alignment: .leading, spacing: 8) {
                                Text(optionDisplayLabel(opt.id))
                                    .hkFont(12.5, .semibold)
                                    .foregroundStyle(palette.inkMuted)
                                WrappingFlowRow(spacing: 7) {
                                    ForEach(opt.values, id: \.self) { val in
                                        let active = (pickedOptions[opt.id] ?? opt.defaultValue) == val
                                        Button {
                                            HibiHaptics.selection()
                                            pickedOptions[opt.id] = val
                                        } label: {
                                            Text(val)
                                                .hkFont(13, active ? .semibold : .medium, mono: true)
                                                .foregroundStyle(active ? palette.inkButtonText : palette.inkPrimary)
                                                .padding(.horizontal, 12)
                                                .padding(.vertical, 6)
                                                .background(active ? palette.inkButtonFill : palette.canvas, in: Capsule())
                                                .overlay {
                                                    if !active {
                                                        Capsule().strokeBorder(palette.divider, lineWidth: 0.75)
                                                    }
                                                }
                                        }
                                        .buttonStyle(HakoniwaPressStyle())
                                    }
                                }
                            }
                            .padding(.vertical, 4)
                        }
                    }
                }

                if loading && providers.isEmpty {
                    HStack(spacing: 10) {
                        ProgressView().tint(palette.inkMuted)
                        Text("正在读取可用编程模型…")
                            .hkFont(14)
                            .foregroundStyle(palette.inkMuted)
                    }
                } else if filteredProviders.isEmpty {
                    Text(query.isEmpty ? "没有取到该设备的可用模型列表。" : "没有匹配的模型。")
                        .hkFont(14)
                        .foregroundStyle(palette.inkMuted)
                } else {
                    ForEach(filteredProviders) { prov in
                        Section(prov.label) {
                            ForEach(prov.models) { m in
                                let isSel = (pickedProvider == prov.id && pickedModel == m.id)
                                Button {
                                    HibiHaptics.selection()
                                    pickedProvider = prov.id
                                    pickedModel = m.id
                                    var nextOpts: [String: String] = [:]
                                    for o in m.options {
                                        if let existing = pickedOptions[o.id], o.values.contains(existing) {
                                            nextOpts[o.id] = existing
                                        } else if !o.defaultValue.isEmpty {
                                            nextOpts[o.id] = o.defaultValue
                                        }
                                    }
                                    pickedOptions = nextOpts
                                } label: {
                                    HStack {
                                        VStack(alignment: .leading, spacing: 2) {
                                            Text(m.label)
                                                .hkFont(15, isSel ? .semibold : .regular)
                                                .foregroundStyle(palette.inkPrimary)
                                            if m.label != m.id {
                                                Text(m.id)
                                                    .hkFont(11.5, .regular, mono: true)
                                                    .foregroundStyle(palette.inkMuted)
                                                    .lineLimit(1)
                                            }
                                        }
                                        Spacer()
                                        if isSel {
                                            Image(systemName: "checkmark")
                                                .font(.system(size: 14, weight: .semibold))
                                                .foregroundStyle(palette.accentText)
                                        }
                                    }
                                    .contentShape(Rectangle())
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                }
            }
            .listStyle(.insetGrouped)
            .scrollContentBackground(.hidden)
            .background(palette.canvas.ignoresSafeArea())
            .searchable(text: $query, placement: .navigationBarDrawer(displayMode: .always), prompt: "搜索模型或引擎")
            .navigationTitle("模型与思考档位")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("应用") {
                        onApply(pickedProvider, pickedModel, pickedOptions)
                        dismiss()
                    }
                    .disabled(!allowAutoDefault && pickedModel.isEmpty)
                    .fontWeight(.semibold)
                }
            }
            .onAppear {
                pickedProvider = currentProvider
                pickedModel = currentModel
                pickedOptions = currentOptions
            }
            .task {
                loading = true
                if let res = await life.loadT3Capabilities(environmentId: environmentId) {
                    providers = res.providers
                    if !allowAutoDefault, pickedProvider.isEmpty, let firstP = res.providers.first {
                        pickedProvider = firstP.id
                        if pickedModel.isEmpty, let firstM = firstP.models.first {
                            pickedModel = firstM.id
                        }
                    }
                }
                loading = false
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .tint(palette.accent)
        .presentationDetents([.medium, .large])
        .presentationDragIndicator(.visible)
    }

    private func optionDisplayLabel(_ id: String) -> String {
        switch id.lowercased() {
        case "thought_level", "reasoningeffort", "reasoning_effort", "effort": return "思考强度"
        case "mode": return "代理模式"
        case "speed": return "速度"
        default: return id
        }
    }
}

// MARK: - 像聊天一样秒开新会话（顶部一行轻胶囊选项目/设备/工作树 + 底部全功能输入栏）

struct T3QuickComposeView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss
    @ObservedObject private var dictation = VoiceDictationEngine.shared

    var initialProject: String = "箱庭"
    var initialEnvironmentId: String = ""
    var initialPrompt: String = ""

    @State private var selectedProject: String = "箱庭"
    @State private var selectedEnvironmentId: String = ""
    @State private var selectedProvider: String = ""
    @State private var selectedModel: String = ""
    @State private var selectedModelOptions: [String: String] = [:]
    @State private var interactionMode: String = "default"
    @State private var runtimeMode: String = "full-access"
    @State private var useWorktree: Bool = true
    @State private var injectCapsule: Bool = true
    @State private var prompt: String = ""
    @State private var pendingAttachments: [T3ThreadDetailView.T3LocalAttachment] = []
    @State private var uploadingAttachment = false
    @State private var showPhotosPicker = false
    @State private var pickedPhotoItems: [PhotosPickerItem] = []
    @State private var showFileImporter = false
    @State private var showCamera = false
    @State private var showModelSheet = false
    @State private var submitting = false
    @State private var errorMessage: String?
    @FocusState private var inputFocused: Bool

    private var uncertain: Bool { life.t3StartAttempt.uncertain }
    private var draftLocked: Bool { submitting || uncertain }

    private var projects: [String] {
        life.t3Overview?.projectNames(for: selectedEnvironmentId) ?? T3OverviewResponse.defaultProjects
    }

    private var deviceOptions: [T3DeviceChip] {
        life.t3Overview?.deviceChips ?? []
    }

    private var selectedDeviceLabel: String {
        let id = life.t3StartAttempt.pendingDraft?.environmentID ?? selectedEnvironmentId
        if id.isEmpty { return life.t3Overview?.kettuOnline == true ? "Studio · Kettu" : "自动设备" }
        return deviceOptions.first(where: { $0.id == id })?.label ?? T3DeviceLabel.short(id)
    }

    private var readyKettuAgents: [KettuAgentSummary] {
        (life.t3Overview?.kettuAgents ?? []).filter(\.isReady)
    }

    private var selectedModelSummary: String {
        if !selectedModel.isEmpty {
            let short = selectedModel.replacingOccurrences(of: "cpa/", with: "")
            return short.count > 18 ? String(short.prefix(17)) + "…" : short
        }
        if !selectedProvider.isEmpty { return selectedProvider }
        return "自动顺位"
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                // 顶部极轻一行胶囊配置条
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 7) {
                        Menu {
                            ForEach(projects, id: \.self) { proj in
                                Button {
                                    HibiHaptics.selection()
                                    selectedProject = proj
                                } label: {
                                    if selectedProject == proj {
                                        Label(proj, systemImage: "checkmark")
                                    } else {
                                        Text(proj)
                                    }
                                }
                            }
                        } label: {
                            composeConfigPill(icon: "folder", text: selectedProject, highlighted: true)
                        }

                        Menu {
                            Button {
                                selectedEnvironmentId = ""
                            } label: {
                                let autoLabel = life.t3Overview?.kettuOnline == true ? "自动（Studio · Kettu）" : "自动设备"
                                if selectedEnvironmentId.isEmpty {
                                    Label(autoLabel, systemImage: "checkmark")
                                } else {
                                    Text(autoLabel)
                                }
                            }
                            ForEach(deviceOptions.filter(\.online)) { dev in
                                Button {
                                    selectedEnvironmentId = dev.id
                                } label: {
                                    if selectedEnvironmentId == dev.id {
                                        Label(dev.label, systemImage: "checkmark")
                                    } else {
                                        Text(dev.label)
                                    }
                                }
                            }
                        } label: {
                            composeConfigPill(icon: "desktopcomputer", text: selectedDeviceLabel)
                        }

                        if !readyKettuAgents.isEmpty {
                            Menu {
                                Button {
                                    HibiHaptics.selection()
                                    selectedProvider = ""
                                    selectedModel = ""
                                } label: {
                                    if selectedProvider.isEmpty {
                                        Label("默认 Agent (Antigravity)", systemImage: "checkmark")
                                    } else {
                                        Text("默认 Agent (Antigravity)")
                                    }
                                }
                                ForEach(readyKettuAgents) { ag in
                                    Button {
                                        HibiHaptics.selection()
                                        selectedProvider = ag.id
                                        selectedModel = ""
                                    } label: {
                                        if selectedProvider == ag.id {
                                            Label(ag.name, systemImage: "checkmark")
                                        } else {
                                            Text(ag.name)
                                        }
                                    }
                                }
                            } label: {
                                let label = readyKettuAgents.first(where: { $0.id == selectedProvider })?.name ?? "Antigravity"
                                composeConfigPill(icon: "cpu", text: label, highlighted: !selectedProvider.isEmpty)
                            }
                        }

                        Button {
                            HibiHaptics.selection()
                            useWorktree.toggle()
                        } label: {
                            composeConfigPill(
                                icon: "arrow.triangle.branch",
                                text: useWorktree ? "独立工作树" : "主工作区",
                                highlighted: useWorktree
                            )
                        }
                        .buttonStyle(.plain)

                        Button {
                            HibiHaptics.selection()
                            injectCapsule.toggle()
                        } label: {
                            composeConfigPill(
                                icon: "sparkles",
                                text: injectCapsule ? "带年轮记忆" : "纯空白",
                                highlighted: injectCapsule
                            )
                        }
                        .buttonStyle(.plain)
                    }
                    .padding(.horizontal, 16)
                    .padding(.vertical, 10)
                }
                .disabled(draftLocked)

                SpaceThinRule()

                // 干净透气留白主画布
                ScrollView {
                    VStack(spacing: 12) {
                        Spacer(minLength: 48)
                        Image(systemName: "terminal")
                            .font(.system(size: 28, weight: .light))
                            .foregroundStyle(palette.inkMuted.opacity(0.7))
                        Text("在「\(selectedProject)」开一条新会话")
                            .hkFont(17, .semibold)
                            .foregroundStyle(palette.inkPrimary)
                        Text("\(selectedDeviceLabel) · \(useWorktree ? "独立隔离工作树" : "直接操作主工作区")")
                            .hkFont(13)
                            .foregroundStyle(palette.inkMuted)
                        if let message = uncertain ? LifeFailure.t3StartUncertain.localizedDescription : errorMessage {
                            Text(message)
                                .hkFont(13.5, .medium)
                                .foregroundStyle(palette.coral)
                                .multilineTextAlignment(.center)
                                .padding(.horizontal, 24)
                                .padding(.top, 6)
                        }
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.horizontal, 20)
                }
                .scrollDismissesKeyboard(.interactively)

                composeBottomBar
            }
            .background(palette.canvas.ignoresSafeArea())
            .interactiveDismissDisabled(submitting)
            .navigationTitle("新会话")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button(uncertain ? "返回列表" : "取消") {
                        if uncertain {
                            Task { await life.loadT3Overview(force: true) }
                        } else {
                            life.t3StartAttempt = T3StartAttempt()
                        }
                        if dictation.isListening { _ = dictation.stopListening() }
                        dismiss()
                    }
                    .disabled(submitting)
                }
                if uncertain {
                    ToolbarItem(placement: .primaryAction) {
                        Button("重置草稿") {
                            life.t3StartAttempt = T3StartAttempt()
                            dismiss()
                        }
                        .disabled(submitting)
                    }
                }
            }
            .sheet(isPresented: $showModelSheet) {
                T3ModelConfigSheet(
                    environmentId: selectedEnvironmentId,
                    currentProvider: selectedProvider,
                    currentModel: selectedModel,
                    currentOptions: selectedModelOptions,
                    allowAutoDefault: true
                ) { prov, mod, opts in
                    selectedProvider = prov
                    selectedModel = mod
                    selectedModelOptions = opts
                }
                .environment(life)
                .environment(\.hkPalette, palette)
            }
            .sheet(isPresented: $showCamera) {
                CameraCaptureSheet { image in
                    if let data = image.jpegData(compressionQuality: 0.85) {
                        Task { await uploadImage(data: data, image: image, name: "camera.jpg") }
                    }
                }
                .ignoresSafeArea()
            }
            .photosPicker(isPresented: $showPhotosPicker, selection: $pickedPhotoItems, maxSelectionCount: 4, matching: .any(of: [.images, .videos]))
            .fileImporter(
                isPresented: $showFileImporter,
                allowedContentTypes: [.movie, .image, .pdf, .plainText, .json, .data],
                allowsMultipleSelection: false
            ) { result in
                if case let .success(urls) = result, let first = urls.first {
                    Task { await uploadPickedFile(url: first) }
                }
            }
            .onChange(of: pickedPhotoItems) { _, items in
                guard !items.isEmpty else { return }
                let batch = items
                pickedPhotoItems = []
                Task {
                    for item in batch {
                        if item.supportedContentTypes.contains(where: { $0.conforms(to: .movie) }),
                           let movie = try? await item.loadTransferable(type: PickedMovieTransferable.self) {
                            await uploadPickedVideo(url: movie.url)
                            try? FileManager.default.removeItem(at: movie.url)
                        } else if let data = try? await item.loadTransferable(type: Data.self) {
                            let img = UIImage(data: data)
                            let jpeg = img?.jpegData(compressionQuality: 0.85) ?? data
                            await uploadImage(data: jpeg, image: img, name: "photo.jpg")
                        }
                    }
                }
            }
            .task { await life.loadT3OverviewIfNeeded() }
            .onAppear {
                if let pending = life.t3StartAttempt.pendingDraft {
                    selectedProject = pending.project
                    selectedEnvironmentId = pending.environmentID
                    selectedProvider = pending.provider
                    selectedModel = pending.model
                    selectedModelOptions = pending.modelOptions
                    interactionMode = pending.interactionMode
                    runtimeMode = pending.runtimeMode
                    useWorktree = pending.worktree
                    injectCapsule = pending.injectCapsule
                    prompt = pending.prompt
                    pendingAttachments = pending.attachments.map { .init(uploaded: $0, thumbnail: nil) }
                } else {
                    selectedProject = initialProject.isEmpty ? "箱庭" : initialProject
                    selectedEnvironmentId = initialEnvironmentId
                    if prompt.isEmpty && !initialPrompt.isEmpty { prompt = initialPrompt }
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.18) { inputFocused = true }
                }
            }
            .onDisappear {
                if dictation.isListening { _ = dictation.stopListening() }
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .tint(palette.accent)
    }

    private func composeConfigPill(icon: String, text: String, highlighted: Bool = false) -> some View {
        HStack(spacing: 5) {
            Image(systemName: icon)
                .font(.system(size: 11.5, weight: .semibold))
            Text(text)
                .hkFont(13, highlighted ? .semibold : .medium)
                .lineLimit(1)
        }
        .foregroundStyle(highlighted ? palette.inkPrimary : palette.inkSecondary)
        .padding(.horizontal, 11)
        .frame(height: 32)
        .background(palette.surface, in: Capsule())
        .overlay(
            Capsule().strokeBorder(
                highlighted ? palette.inkPrimary.opacity(0.24) : palette.divider,
                lineWidth: 0.75
            )
        )
    }

    private var composeBottomBar: some View {
        let trimmed = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        let canSend = (!trimmed.isEmpty || !pendingAttachments.isEmpty) && !submitting && !uploadingAttachment
        let isPlan = (interactionMode == "plan")

        return VStack(alignment: .leading, spacing: 6) {
            if !pendingAttachments.isEmpty || uploadingAttachment {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(pendingAttachments) { item in
                            ZStack(alignment: .topTrailing) {
                                ZStack {
                                    if let thumb = item.thumbnail {
                                        Image(uiImage: thumb).resizable().scaledToFill()
                                    } else {
                                        Image(systemName: item.isVideo ? "video.fill" : "doc.fill")
                                            .font(.system(size: 18))
                                            .foregroundStyle(palette.inkMuted)
                                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                                            .background(palette.surfaceMuted)
                                    }
                                    if item.isVideo {
                                        Image(systemName: "play.circle.fill")
                                            .font(.system(size: 20))
                                            .foregroundStyle(.white, .black.opacity(0.55))
                                    }
                                }
                                .frame(width: 52, height: 52)
                                .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                                Button {
                                    pendingAttachments.removeAll { $0.id == item.id }
                                } label: {
                                    Image(systemName: "xmark.circle.fill")
                                        .font(.system(size: 16))
                                        .foregroundStyle(.white, .black.opacity(0.65))
                                }
                                .offset(x: 4, y: -4)
                                .disabled(draftLocked)
                            }
                        }
                        if uploadingAttachment {
                            ProgressView()
                                .frame(width: 52, height: 52)
                                .background(palette.surfaceMuted, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                        }
                    }
                    .padding(.horizontal, 12)
                    .padding(.top, 6)
                }
            }

            // 第一行：整宽宽敞输入区（与会话详情页 1:1 统一）
            TextField("说清要做的事，点发送开干…", text: $prompt, axis: .vertical)
                .focused($inputFocused)
                .disabled(draftLocked)
                .lineLimit(1...6)
                .hkFont(16)
                .foregroundStyle(palette.inkPrimary)
                .padding(.horizontal, 14)
                .padding(.top, pendingAttachments.isEmpty && !uploadingAttachment ? 10 : 2)
                .padding(.bottom, 2)

            // 第二行：轻量附件、模型、模式与发送按钮
            HStack(alignment: .center, spacing: 6) {
                Menu {
                    Section("添加媒体与文件") {
                        Button { inputFocused = false; showPhotosPicker = true } label: { Label("相册选图 / 视频", systemImage: "photo.on.rectangle.angled") }
                        Button { inputFocused = false; showCamera = true } label: { Label("拍照", systemImage: "camera") }
                        Button { inputFocused = false; showFileImporter = true } label: { Label("选取文件", systemImage: "folder") }
                        if UIPasteboard.general.hasImages {
                            Button {
                                if let img = UIPasteboard.general.image, let data = img.jpegData(compressionQuality: 0.85) {
                                    Task { await uploadImage(data: data, image: img, name: "paste.jpg") }
                                }
                            } label: {
                                Label("粘贴剪贴板截图", systemImage: "doc.on.clipboard")
                            }
                        }
                    }

                    Section("执行模式") {
                        Button {
                            HibiHaptics.selection()
                            interactionMode = isPlan ? "default" : "plan"
                        } label: {
                            Label(
                                isPlan ? "计划模式（已开启）" : "切换为计划模式",
                                systemImage: isPlan ? "checkmark.circle.fill" : "list.bullet.clipboard"
                            )
                        }
                    }

                    Menu("权限：\(runtimeMode == "approval-required" ? "需审批" : (runtimeMode == "auto-accept-edits" ? "自动改文件" : "全权限"))") {
                        ForEach([
                            ("full-access", "全权限"),
                            ("auto-accept-edits", "自动改文件"),
                            ("approval-required", "每步审批"),
                        ], id: \.0) { code, label in
                            Button {
                                runtimeMode = code
                            } label: {
                                if runtimeMode == code {
                                    Label(label, systemImage: "checkmark")
                                } else {
                                    Text(label)
                                }
                            }
                        }
                    }
                } label: {
                    Image(systemName: "plus")
                        .font(.system(size: 16.5, weight: .medium))
                        .foregroundStyle(palette.inkPrimary)
                        .frame(width: 32, height: 32)
                        .background(palette.surfaceMuted.opacity(0.85), in: Circle())
                }
                .accessibilityLabel("更多输入与模式选项")
                .disabled(draftLocked)

                Button {
                    HibiHaptics.selection()
                    inputFocused = false
                    showModelSheet = true
                } label: {
                    HStack(spacing: 4) {
                        if isPlan {
                            Circle().fill(palette.accent).frame(width: 6, height: 6)
                        }
                        Text(selectedModelSummary)
                            .hkFont(12.5, .medium)
                            .lineLimit(1)
                        Image(systemName: "chevron.down")
                            .font(.system(size: 9, weight: .bold))
                            .foregroundStyle(palette.inkMuted)
                    }
                    .foregroundStyle(isPlan ? palette.accentText : palette.inkSecondary)
                    .padding(.horizontal, 10)
                    .frame(height: 30)
                    .background(palette.surfaceMuted.opacity(0.72), in: Capsule())
                }
                .buttonStyle(HakoniwaPressStyle())
                .accessibilityLabel("选择模型：\(selectedModelSummary)")
                .disabled(draftLocked)

                if isPlan {
                    Text("Plan")
                        .hkFont(11.5, .semibold, mono: true)
                        .foregroundStyle(palette.accentText)
                        .padding(.horizontal, 8)
                        .frame(height: 26)
                        .background(palette.accent.opacity(0.14), in: Capsule())
                }

                Spacer(minLength: 4)

                Button {
                    HibiHaptics.light()
                    if dictation.isListening {
                        _ = dictation.stopListening()
                    } else {
                        let prefix = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
                        Task {
                            await dictation.startListening { partial in
                                guard !partial.isEmpty else { return }
                                prompt = prefix.isEmpty ? partial : "\(prefix) \(partial)"
                            }
                        }
                    }
                } label: {
                    Image(systemName: dictation.isListening ? "waveform.circle.fill" : "mic")
                        .font(.system(size: 17, weight: .medium))
                        .foregroundStyle(dictation.isListening ? palette.coral : palette.inkMuted)
                        .frame(width: 34, height: 34)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("语音口述任务")
                .disabled(draftLocked)

                Button {
                    submit()
                } label: {
                    Group {
                        if submitting {
                            ProgressView().controlSize(.mini).tint(palette.inkButtonText)
                        } else {
                            Image(systemName: uncertain ? "arrow.clockwise" : "arrow.up")
                                .font(.system(size: 14.5, weight: .bold))
                        }
                    }
                    .foregroundStyle(canSend ? palette.inkButtonText : palette.inkMuted)
                    .frame(width: 34, height: 34)
                    .background(canSend ? palette.inkButtonFill : palette.surfaceMuted, in: Circle())
                }
                .buttonStyle(HakoniwaPressStyle())
                .disabled(!canSend)
                .accessibilityLabel(uncertain ? "在原设备重试" : "发送并启动新会话")
            }
            .padding(.horizontal, 8)
            .padding(.bottom, 7)
        }
        .spaceComposerSurface()
        .padding(.horizontal, 12)
        .padding(.top, 6)
        .padding(.bottom, 8)
        .background(palette.canvas)
    }

    private func uploadImage(data: Data, image: UIImage?, name: String) async {
        uploadingAttachment = true
        defer { uploadingAttachment = false }
        do {
            let uploaded = try await life.uploadT3Attachment(
                data: data,
                name: name,
                mimeType: "image/jpeg",
                environmentId: selectedEnvironmentId
            )
            pendingAttachments.append(T3ThreadDetailView.T3LocalAttachment(uploaded: uploaded, thumbnail: image))
            HibiHaptics.light()
        } catch {
            errorMessage = "上传附件失败：\(error.localizedDescription)"
        }
    }

    private func uploadPickedVideo(url: URL) async {
        uploadingAttachment = true
        defer { uploadingAttachment = false }
        do {
            let prepared = try await T3MediaUploadHelper.prepareVideo(at: url)
            let uploaded = try await life.uploadT3Attachment(
                data: prepared.data,
                name: prepared.name,
                mimeType: prepared.mimeType,
                environmentId: selectedEnvironmentId
            )
            pendingAttachments.append(T3ThreadDetailView.T3LocalAttachment(uploaded: uploaded, thumbnail: prepared.thumbnail))
            HibiHaptics.light()
        } catch {
            errorMessage = "上传视频失败：\(error.localizedDescription)"
        }
    }

    private func uploadPickedFile(url: URL) async {
        let accessed = url.startAccessingSecurityScopedResource()
        defer { if accessed { url.stopAccessingSecurityScopedResource() } }
        let ext = url.pathExtension.lowercased()
        if ["mp4", "mov", "m4v", "webm"].contains(ext) {
            await uploadPickedVideo(url: url)
            return
        }
        uploadingAttachment = true
        defer { uploadingAttachment = false }
        do {
            let data = try Data(contentsOf: url)
            let mime = T3MediaUploadHelper.inferMimeType(for: url)
            let thumb = mime.hasPrefix("image/") ? UIImage(data: data) : nil
            let uploaded = try await life.uploadT3Attachment(
                data: data,
                name: url.lastPathComponent.isEmpty ? "file.bin" : url.lastPathComponent,
                mimeType: mime,
                environmentId: selectedEnvironmentId
            )
            pendingAttachments.append(T3ThreadDetailView.T3LocalAttachment(uploaded: uploaded, thumbnail: thumb))
            HibiHaptics.light()
        } catch {
            errorMessage = "上传文件失败：\(error.localizedDescription)"
        }
    }

    private func submit() {
        let clean = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        let attachments = pendingAttachments.map(\.uploaded)
        guard (!clean.isEmpty || !attachments.isEmpty), !submitting, !uploadingAttachment else { return }
        let environmentID = selectedEnvironmentId.isEmpty ? (life.t3Overview?.environment?.id ?? "") : selectedEnvironmentId
        let draft = life.t3StartAttempt.pendingDraft ?? T3StartDraft(
            project: selectedProject, prompt: clean, environmentID: environmentID,
            provider: selectedProvider, model: selectedModel, modelOptions: selectedModelOptions,
            interactionMode: interactionMode, runtimeMode: runtimeMode, worktree: useWorktree,
            injectCapsule: injectCapsule, attachments: attachments
        )
        guard !draft.environmentID.isEmpty else {
            errorMessage = "暂时没读到目标设备，请稍后再试。"
            Task { await life.loadT3Overview(force: true) }
            return
        }
        guard let messageID = life.t3StartAttempt.begin(draft) else { return }
        inputFocused = false
        if dictation.isListening { _ = dictation.stopListening() }
        submitting = true
        errorMessage = nil
        let epoch = life.authEpoch
        Task {
            do {
                let res = try await life.startT3Thread(draft, initialMessageID: messageID)
                submitting = false
                guard epoch == life.authEpoch else { return }
                life.t3StartAttempt = T3StartAttempt()
                dismiss()
                if !res.threadId.isEmpty {
                    try? await Task.sleep(for: .milliseconds(220))
                    life.openT3Thread(T3ThreadJumpTarget(
                        threadId: res.threadId,
                        environmentId: res.environmentId.isEmpty ? draft.environmentID : res.environmentId,
                        title: String(draft.prompt.prefix(48))
                    ))
                }
            } catch {
                submitting = false
                guard epoch == life.authEpoch else { return }
                life.t3StartAttempt.recordFailure(error)
                errorMessage = error.localizedDescription
            }
        }
    }
}
