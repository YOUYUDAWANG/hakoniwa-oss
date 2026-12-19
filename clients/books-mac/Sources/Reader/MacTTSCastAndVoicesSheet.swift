import AVFoundation
import SwiftUI

/// Mac 角色与音色面板：点选角色原地展开试听选声线，底层引擎与手动添加收进折叠「高级选项」，无套娃卡片框。
struct MacTTSCastAndVoicesSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss
    @Bindable var player: BookTTSPlayer

    enum Tab: String, CaseIterable, Identifiable {
        case cast = "本章角色"
        case saved = "声线库"
        case catalog = "更多声线"
        var id: String { rawValue }
    }

    @State private var tab: Tab = .cast
    @State private var expandedRole: String? = nil // "__narrator__" or speaker name
    @State private var showAdvanced = false
    @State private var savedLangFilter = "all"
    @State private var catalogLang = "ja"
    @State private var catalogTag = "anime"
    @State private var catalogQuery = ""
    @State private var catalogVoices: [BookTTSVoice] = []
    @State private var catalogLoading = false
    @State private var catalogError: String?

    @State private var newName = ""
    @State private var newRefId = ""
    @State private var newLang = "ja"
    @State private var addingVoice = false
    @State private var formFeedback: String?

    @State private var previewPlayer: AVAudioPlayer?
    @State private var previewingID: String?
    @State private var previewLoadingID: String?
    @State private var showPronunciations = false

    private var savedFishList: [BookTTSVoice] {
        life.books.ttsVoices.isEmpty ? BookTTSVoice.builtinPresets : life.books.ttsVoices
    }

    private var edgeList: [BookTTSVoice] {
        life.books.edgeTTSVoices.isEmpty ? BookTTSVoice.edgePresets : life.books.edgeTTSVoices
    }

    private var activeVoicePool: [BookTTSVoice] {
        let lang = player.currentBookLangCode
        let pool = player.isEdgeEngine ? edgeList : savedFishList
        let matched = pool.filter { $0.referenceId.isEmpty || $0.lang.lowercased().hasPrefix(lang) }
        return matched.isEmpty ? pool : matched
    }

    private var availableModels: [String] {
        let base = life.books.ttsModels.isEmpty
            ? ["irodori-v5", "s3-pro-free", "s2.1-pro-free", "edge-neural"]
            : life.books.ttsModels
        return base.contains("edge-neural") ? base : (base + ["edge-neural"])
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("角色与音色")
                    .font(.system(size: 18, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.label)
                Spacer()
                Button {
                    showPronunciations = true
                } label: {
                    Label("发音词典", systemImage: "character.bubble")
                        .font(.system(size: 12.5, weight: .medium))
                }
                .controlSize(.regular)

                Button("完成") {
                    stopPreview()
                    dismiss()
                }
                .keyboardShortcut(.cancelAction)
            }
            .padding(.horizontal, 22)
            .padding(.top, 18)
            .padding(.bottom, 12)

            Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)

            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    Picker("", selection: $tab) {
                        Text(Tab.cast.rawValue).tag(Tab.cast)
                        Text(Tab.saved.rawValue).tag(Tab.saved)
                        if !player.isEdgeEngine {
                            Text(Tab.catalog.rawValue).tag(Tab.catalog)
                        }
                    }
                    .pickerStyle(.segmented)
                    .labelsHidden()

                    switch tab {
                    case .cast:
                        castSection
                    case .saved:
                        if player.isEdgeEngine {
                            edgeVoicesSection
                        } else {
                            savedVoicesSection
                        }
                    case .catalog:
                        catalogSection
                    }

                    Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)
                    advancedSection
                }
                .padding(22)
            }
        }
        .frame(width: 560, height: 600)
        .background(MacShuxiTheme.canvas)
        .onAppear {
            let lang = player.currentBookLangCode
            catalogLang = lang
            newLang = lang
            tab = (player.multiVoice && player.isActive) ? .cast : .saved
        }
        .task {
            await life.fetchTTSVoices()
            _ = await life.fetchTTSPronunciations(bookId: player.activeBook?.id)
        }
        .onChange(of: tab) { _, next in
            if next == .catalog && catalogVoices.isEmpty && !player.isEdgeEngine {
                Task { await loadCatalog() }
            }
        }
        .onDisappear { stopPreview() }
        .sheet(isPresented: $showPronunciations) {
            MacTTSPronunciationsSheet(player: player)
        }
    }

    // MARK: - Tab 1: 本章角色与原地选声线

    private var castSection: some View {
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 12) {
                Toggle(isOn: Binding(
                    get: { player.multiVoice },
                    set: { player.setMultiVoice(enabled: $0) }
                )) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("多角色自动分声线")
                            .font(.system(size: 13.5, weight: .semibold))
                            .foregroundStyle(MacShuxiTheme.label)
                        Text("按出场人物自动分角，全书记忆已配声线")
                            .font(.system(size: 11.5))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                    }
                }

                if !player.isEdgeEngine {
                    actingPicker("旁白感情", narration: true)
                    actingPicker("对白感情", narration: false)
                }

                HStack {
                    Text("换人停顿")
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(MacShuxiTheme.label)
                    Spacer()
                    Picker("", selection: Binding(get: { player.speakerPauseMs }, set: { player.speakerPauseMs = $0 })) {
                        ForEach([0, 120, 240, 400, 600], id: \.self) { ms in
                            Text("\(ms) ms").tag(ms)
                        }
                    }
                    .labelsHidden()
                    .frame(width: 110)
                }

                if !player.multiVoice {
                    Toggle("旁白 / 对白双声线", isOn: Binding(
                        get: { player.dualVoice },
                        set: { player.setDualVoice(enabled: $0) }
                    ))
                    .font(.system(size: 13, weight: .medium))
                }
            }

            Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)

            // 旁白行（点选原地展开声线选择）
            expandableRoleBlock(
                roleKey: "__narrator__",
                name: "旁白",
                meta: "正文叙述",
                currentVoiceId: player.selectedVoice
            ) { voiceId in
                let nextModel = voiceId.hasPrefix("irodori:") ? "irodori-v5" : player.resolvedSafeModel()
                player.setVoice(model: nextModel, voiceId: voiceId)
            }

            if player.multiVoice {
                Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5)

                HStack {
                    Text("本章出场角色")
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(MacShuxiTheme.label)
                    if player.scriptLoading {
                        ProgressView().controlSize(.small)
                    }
                    Spacer()
                    Button("重新分角") {
                        Task { await player.refreshChapterScript() }
                    }
                    .controlSize(.small)
                    .disabled(player.scriptLoading)

                    if !player.speakerCast.isEmpty {
                        Button("恢复默认") {
                            Task { await player.resetSpeakerCast() }
                        }
                        .controlSize(.small)
                    }
                }

                if player.chapterSpeakers.isEmpty {
                    Text(player.scriptLoading ? "正在分析本章出场人物…" : "本章暂无明确角色对白，开播后自动识别。")
                        .font(.system(size: 12.5))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                        .padding(.vertical, 6)
                } else {
                    VStack(spacing: 0) {
                        ForEach(Array(player.chapterSpeakers.enumerated()), id: \.element.id) { idx, spk in
                            if idx > 0 { Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5) }
                            let assigned = player.speakerCast[spk.name] ?? spk.voiceId
                            let meta = [spk.lineCount > 0 ? "\(spk.lineCount) 句" : "", spk.trait].filter { !$0.isEmpty }.joined(separator: " · ")
                            expandableRoleBlock(
                                roleKey: spk.name,
                                name: spk.name,
                                meta: meta,
                                currentVoiceId: assigned
                            ) { voiceId in
                                Task { await player.overrideSpeakerVoice(speaker: spk.name, voiceId: voiceId) }
                            }
                        }
                    }
                }
            }
        }
    }

    private func expandableRoleBlock(
        roleKey: String,
        name: String,
        meta: String,
        currentVoiceId: String,
        onSelectVoice: @escaping (String) -> Void
    ) -> some View {
        let isExpanded = expandedRole == roleKey
        return VStack(alignment: .leading, spacing: 0) {
            Button {
                withAnimation(.easeOut(duration: 0.16)) {
                    expandedRole = isExpanded ? nil : roleKey
                }
            } label: {
                HStack(spacing: 10) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(name)
                            .font(.system(size: 13.5, weight: .semibold))
                            .foregroundStyle(MacShuxiTheme.label)
                        if !meta.isEmpty {
                            Text(meta)
                                .font(.system(size: 11.5))
                                .foregroundStyle(MacShuxiTheme.labelTertiary)
                                .lineLimit(1)
                        }
                    }
                    Spacer()
                    Text(displayName(forVoiceId: currentVoiceId))
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(MacShuxiTheme.accentAdaptive)
                        .lineLimit(1)
                    Image(systemName: isExpanded ? "chevron.up" : "chevron.down")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(MacShuxiTheme.labelTertiary)
                }
                .padding(.vertical, 10)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if isExpanded {
                VStack(spacing: 0) {
                    ForEach(Array(activeVoicePool.enumerated()), id: \.element.id) { idx, voice in
                        if idx > 0 { Rectangle().fill(MacShuxiTheme.hairline.opacity(0.6)).frame(height: 0.5) }
                        let picked = currentVoiceId == voice.referenceId
                        HStack(spacing: 10) {
                            Button {
                                Task { await togglePreview(voice) }
                            } label: {
                                Group {
                                    if previewLoadingID == voice.referenceId {
                                        ProgressView().controlSize(.mini)
                                    } else {
                                        Image(systemName: previewingID == voice.referenceId ? "stop.circle.fill" : "play.circle")
                                            .font(.system(size: 16))
                                            .foregroundStyle(previewingID == voice.referenceId ? MacShuxiTheme.accentAdaptive : MacShuxiTheme.labelSecondary)
                                    }
                                }
                                .frame(width: 24, height: 24)
                            }
                            .buttonStyle(.plain)
                            .help("试听")

                            Button {
                                stopPreview()
                                onSelectVoice(voice.referenceId)
                                withAnimation(.easeOut(duration: 0.16)) { expandedRole = nil }
                            } label: {
                                HStack {
                                    VStack(alignment: .leading, spacing: 1.5) {
                                        Text(voice.name)
                                            .font(.system(size: 12.5, weight: picked ? .semibold : .regular))
                                            .foregroundStyle(picked ? MacShuxiTheme.accentAdaptive : MacShuxiTheme.label)
                                        if !voice.description.isEmpty {
                                            Text(voice.description)
                                                .font(.system(size: 11))
                                                .foregroundStyle(MacShuxiTheme.labelTertiary)
                                                .lineLimit(1)
                                        }
                                    }
                                    Spacer()
                                    if picked {
                                        Image(systemName: "checkmark")
                                            .font(.system(size: 11.5, weight: .semibold))
                                            .foregroundStyle(MacShuxiTheme.accentAdaptive)
                                    }
                                }
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                        .padding(.vertical, 7)
                    }
                }
                .padding(.leading, 14)
                .padding(.bottom, 8)
                .transition(.opacity)
            }
        }
    }

    private func actingPicker(_ title: String, narration: Bool) -> some View {
        HStack {
            Text(title)
                .font(.system(size: 13, weight: .medium))
                .foregroundStyle(MacShuxiTheme.label)
            Spacer()
            Picker("", selection: Binding(
                get: { player.emotionTags ? (narration ? player.narrationLevel : player.dialogueLevel) : 0 },
                set: { player.setActing(narration: narration, level: $0) }
            )) {
                Text("关闭").tag(0)
                Text("克制").tag(1)
                Text("自然").tag(2)
                Text("鲜活").tag(3)
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .frame(width: 220)
        }
    }

    // MARK: - Tab 2: 声线库

    private var edgeVoicesSection: some View {
        VStack(spacing: 0) {
            ForEach(Array(edgeList.enumerated()), id: \.element.id) { idx, voice in
                if idx > 0 { Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5) }
                voiceRow(voice, deletable: false, fromCatalog: false)
            }
        }
    }

    private var savedVoicesSection: some View {
        let filtered = savedFishList.filter { v in
            savedLangFilter == "all" || v.lang.lowercased().hasPrefix(savedLangFilter)
        }
        return VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 6) {
                langPill("all", "全部")
                langPill("ja", "日语")
                langPill("zh", "中文")
                langPill("en", "英语")
                Spacer()
                Text("\(filtered.count) 个声线")
                    .font(.system(size: 11.5).monospacedDigit())
                    .foregroundStyle(MacShuxiTheme.labelTertiary)
            }

            VStack(spacing: 0) {
                ForEach(Array(filtered.enumerated()), id: \.element.id) { idx, voice in
                    if idx > 0 { Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5) }
                    voiceRow(voice, deletable: !voice.builtin, fromCatalog: false)
                }
            }
        }
    }

    // MARK: - Tab 3: 更多声线

    private var catalogSection: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                TextField("搜索声优或风格关键词…", text: $catalogQuery)
                    .textFieldStyle(.plain)
                    .padding(.horizontal, 10)
                    .frame(height: 28)
                    .background(MacShuxiTheme.surfaceSubtle, in: Capsule())
                    .onSubmit { Task { await loadCatalog() } }

                Picker("", selection: $catalogLang) {
                    Text("日语").tag("ja")
                    Text("中文").tag("zh")
                    Text("英语").tag("en")
                }
                .labelsHidden()
                .frame(width: 72)
                .onChange(of: catalogLang) { _, _ in Task { await loadCatalog() } }

                Picker("", selection: $catalogTag) {
                    Text("二次元").tag("anime")
                    Text("有声书").tag("audiobook")
                    Text("温柔").tag("calm")
                    Text("全部").tag("")
                }
                .labelsHidden()
                .frame(width: 84)
                .onChange(of: catalogTag) { _, _ in Task { await loadCatalog() } }

                Button("搜索") { Task { await loadCatalog() } }
                    .disabled(catalogLoading)
            }

            if catalogLoading && catalogVoices.isEmpty {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("正在加载声线…")
                        .font(.system(size: 12.5))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 36)
            } else if let catalogError, catalogVoices.isEmpty {
                Text(catalogError)
                    .font(.system(size: 12.5))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                    .padding(.vertical, 24)
            } else {
                VStack(spacing: 0) {
                    ForEach(Array(catalogVoices.enumerated()), id: \.element.id) { idx, voice in
                        if idx > 0 { Rectangle().fill(MacShuxiTheme.hairline).frame(height: 0.5) }
                        voiceRow(voice, deletable: false, fromCatalog: true)
                    }
                }
            }
        }
    }

    // MARK: - 折叠高级选项（自然人话声音风格 + 手动导入声线）

    private var advancedSection: some View {
        DisclosureGroup(isExpanded: $showAdvanced) {
            VStack(alignment: .leading, spacing: 14) {
                VStack(alignment: .leading, spacing: 7) {
                    Text("朗读质感")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                    HStack(spacing: 7) {
                        ForEach(availableModels, id: \.self) { m in
                            let active = player.resolvedSafeModel() == m
                            Button {
                                stopPreview()
                                let nextVoice: String
                                if m == "edge-neural" {
                                    nextVoice = player.selectedVoice.hasSuffix("Neural") ? player.selectedVoice : ""
                                    if tab == .catalog { tab = .saved }
                                } else {
                                    nextVoice = player.selectedVoice.hasSuffix("Neural") ? "" : player.selectedVoice
                                }
                                player.setVoice(model: m, voiceId: nextVoice)
                            } label: {
                                Text(humanEngineTitle(m))
                                    .font(.system(size: 12, weight: active ? .semibold : .regular))
                                    .foregroundStyle(active ? MacShuxiTheme.primaryButtonFg : MacShuxiTheme.labelSecondary)
                                    .frame(maxWidth: .infinity)
                                    .frame(height: 28)
                                    .background(active ? MacShuxiTheme.primaryButtonBg : MacShuxiTheme.surfaceSubtle, in: Capsule())
                            }
                            .buttonStyle(MacShuxiPressStyle())
                        }
                    }
                }

                if !player.isEdgeEngine {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("导入自定义声线")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                        HStack(spacing: 8) {
                            TextField("名称", text: $newName)
                                .textFieldStyle(.plain)
                                .padding(.horizontal, 9)
                                .frame(width: 126, height: 28)
                                .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 7, style: .continuous))
                            TextField("声线链接或编号", text: $newRefId)
                                .textFieldStyle(.plain)
                                .padding(.horizontal, 9)
                                .frame(height: 28)
                                .background(MacShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 7, style: .continuous))
                            Picker("", selection: $newLang) {
                                Text("日语").tag("ja")
                                Text("中文").tag("zh")
                                Text("英语").tag("en")
                            }
                            .labelsHidden()
                            .frame(width: 68)
                            Button(addingVoice ? "保存…" : "添加") {
                                Task { await addCustomVoice() }
                            }
                            .disabled(addingVoice || newName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || newRefId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                        }
                        if let formFeedback {
                            Text(formFeedback)
                                .font(.system(size: 11.5))
                                .foregroundStyle(MacShuxiTheme.accentAdaptive)
                        }
                    }
                }
            }
            .padding(.top, 10)
        } label: {
            HStack {
                Text("高级选项")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(MacShuxiTheme.labelSecondary)
                Spacer()
                Text(humanEngineTitle(player.resolvedSafeModel()))
                    .font(.system(size: 11.5))
                    .foregroundStyle(MacShuxiTheme.labelTertiary)
            }
        }
    }

    private func voiceRow(_ voice: BookTTSVoice, deletable: Bool, fromCatalog: Bool) -> some View {
        let isSelected = !player.selectedVoice.isEmpty && player.selectedVoice == voice.referenceId

        return HStack(spacing: 12) {
            Button {
                Task { await togglePreview(voice) }
            } label: {
                ZStack {
                    Circle().fill(MacShuxiTheme.surfaceSubtle).frame(width: 30, height: 30)
                    if previewLoadingID == voice.referenceId {
                        ProgressView().controlSize(.mini)
                    } else {
                        Image(systemName: previewingID == voice.referenceId ? "stop.fill" : "play.fill")
                            .font(.system(size: 11))
                            .foregroundStyle(previewingID == voice.referenceId ? MacShuxiTheme.accentAdaptive : MacShuxiTheme.label)
                    }
                }
            }
            .buttonStyle(.plain)
            .help("试听声线")

            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(voice.name)
                        .font(.system(size: 13.5, weight: isSelected ? .semibold : .medium))
                        .foregroundStyle(isSelected ? MacShuxiTheme.accentAdaptive : MacShuxiTheme.label)
                    Text(langLabel(voice.lang))
                        .font(.system(size: 10.5))
                        .foregroundStyle(MacShuxiTheme.labelTertiary)
                }
                if !voice.description.isEmpty {
                    Text(voice.description)
                        .font(.system(size: 11.5))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                        .lineLimit(1)
                }
            }

            Spacer()

            if deletable {
                Button {
                    Task { _ = await life.deleteTTSVoice(referenceId: voice.referenceId) }
                } label: {
                    Image(systemName: "trash")
                        .font(.system(size: 12))
                        .foregroundStyle(MacShuxiTheme.labelTertiary)
                }
                .buttonStyle(.plain)
                .help("移出收藏")
            }

            Button {
                if fromCatalog {
                    Task {
                        let res = await life.addTTSVoice(
                            name: voice.name,
                            referenceId: voice.referenceId,
                            lang: voice.lang,
                            description: voice.description,
                            sampleAudio: voice.sampleAudio
                        )
                        if res.ok { assignVoice(res.resolvedId) }
                    }
                } else {
                    assignVoice(voice.referenceId)
                }
            } label: {
                Text(isSelected ? "使用中" : (fromCatalog ? "收藏并用" : "选用"))
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(isSelected ? MacShuxiTheme.accentAdaptive : MacShuxiTheme.primaryButtonFg)
                    .padding(.horizontal, 12)
                    .frame(height: 26)
                    .background(
                        isSelected ? MacShuxiTheme.accentAdaptive.opacity(0.14) : MacShuxiTheme.primaryButtonBg,
                        in: Capsule()
                    )
            }
            .buttonStyle(MacShuxiPressStyle())
        }
        .padding(.vertical, 9)
    }

    private func langPill(_ code: String, _ title: String) -> some View {
        let active = savedLangFilter == code
        return Button {
            savedLangFilter = code
        } label: {
            Text(title)
                .font(.system(size: 11.5, weight: active ? .semibold : .regular))
                .foregroundStyle(active ? MacShuxiTheme.primaryButtonFg : MacShuxiTheme.labelSecondary)
                .padding(.horizontal, 10)
                .padding(.vertical, 4)
                .background(active ? MacShuxiTheme.primaryButtonBg : MacShuxiTheme.surfaceSubtle, in: Capsule())
        }
        .buttonStyle(.plain)
    }

    // MARK: - 动作

    private func assignVoice(_ voiceId: String) {
        stopPreview()
        let nextModel = voiceId.hasPrefix("irodori:") ? "irodori-v5" : player.resolvedSafeModel()
        player.setVoice(model: nextModel, voiceId: voiceId)
    }

    private func addCustomVoice() async {
        addingVoice = true
        defer { addingVoice = false }
        let res = await life.addTTSVoice(
            name: newName.trimmingCharacters(in: .whitespacesAndNewlines),
            referenceId: newRefId,
            lang: newLang
        )
        if res.ok {
            newName = ""
            newRefId = ""
            formFeedback = "已添加到声线库"
        } else {
            formFeedback = res.error ?? "添加失败"
        }
    }

    private func loadCatalog() async {
        catalogLoading = true
        catalogError = nil
        defer { catalogLoading = false }
        do {
            catalogVoices = try await life.fetchTTSCatalog(query: catalogQuery, lang: catalogLang, tag: catalogTag)
        } catch {
            catalogError = error.localizedDescription
        }
    }

    private func togglePreview(_ voice: BookTTSVoice) async {
        if previewingID == voice.referenceId {
            stopPreview()
            return
        }
        stopPreview()
        if player.isPlaying { player.pause() }
        previewLoadingID = voice.referenceId
        defer { previewLoadingID = nil }
        do {
            let data: Data
            if !voice.sampleAudio.isEmpty, voice.sampleAudio.hasPrefix("/") {
                data = try await life.fetchTTSPreview(path: voice.sampleAudio)
            } else if !voice.sampleAudio.isEmpty, let url = URL(string: voice.sampleAudio) {
                let (raw, _) = try await URLSession.shared.data(from: url)
                data = raw
            } else {
                let samplePath = "api/books/tts/preview?reference_id=\(voice.referenceId)&model=\(player.resolvedSafeModel())&lang=\(voice.lang)"
                data = try await life.fetchTTSPreview(path: samplePath)
            }
            let av = try AVAudioPlayer(data: data)
            av.prepareToPlay()
            av.play()
            previewPlayer = av
            previewingID = voice.referenceId
            let waitSecs = max(0.3, av.duration + 0.15)
            let refId = voice.referenceId
            Task { @MainActor in
                try? await Task.sleep(for: .seconds(waitSecs))
                if previewPlayer === av, previewingID == refId {
                    stopPreview()
                }
            }
        } catch {
            life.showNotice("试听失败：\(error.localizedDescription)")
        }
    }

    private func stopPreview() {
        previewPlayer?.stop()
        previewPlayer = nil
        previewingID = nil
    }

    private func displayName(forVoiceId vid: String) -> String {
        let pool = player.isEdgeEngine ? edgeList : savedFishList
        if let hit = pool.first(where: { $0.referenceId == vid }) { return hit.name }
        return vid.isEmpty ? "默认声线" : String(vid.prefix(8))
    }

    private func langLabel(_ code: String) -> String {
        switch code.lowercased() {
        case "ja": "日语"
        case "zh": "中文"
        case "en": "英语"
        default: "多语"
        }
    }

    private func humanEngineTitle(_ m: String) -> String {
        switch m {
        case "irodori-v5": "电影感表演"
        case "s3-pro-free": "高表现力"
        case "s2.1-pro-free": "自然均衡"
        case "edge-neural": "极速稳定"
        default: m
        }
    }
}
