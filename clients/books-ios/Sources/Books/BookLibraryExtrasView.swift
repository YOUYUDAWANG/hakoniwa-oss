import AVFoundation
import PhotosUI
import SwiftUI
import UIKit

// MARK: - 1. iOS 原生离线系统词典（大辞林 / 牛津 / 现代汉语）

struct SystemDictionarySheet: UIViewControllerRepresentable {
    let term: String

    func makeUIViewController(context: Context) -> UIReferenceLibraryViewController {
        UIReferenceLibraryViewController(term: term)
    }

    func updateUIViewController(_ uiViewController: UIReferenceLibraryViewController, context: Context) {}
}

// MARK: - 2. 书中插图原生全屏灯箱（双指缩放 / 双击放大 / 下滑关闭 / 分享保存）

struct BookImageLightboxView: View {
    let image: UIImage
    let onClose: () -> Void

    @State private var scale: CGFloat = 1
    @State private var lastScale: CGFloat = 1
    @State private var offset: CGSize = .zero
    @State private var lastOffset: CGSize = .zero
    @State private var dismissDragY: CGFloat = 0

    var body: some View {
        ZStack {
            Color.black.opacity(max(0.25, 0.94 - Double(abs(dismissDragY)) / 420.0))
                .ignoresSafeArea()
                .onTapGesture {
                    if scale <= 1.02 { onClose() }
                }

            Image(uiImage: image)
                .resizable()
                .scaledToFit()
                .scaleEffect(scale)
                .offset(x: offset.width, y: offset.height + dismissDragY)
                .gesture(
                    MagnificationGesture()
                        .onChanged { val in
                            scale = min(max(lastScale * val, 1.0), 5.0)
                        }
                        .onEnded { _ in
                            lastScale = scale
                            if scale <= 1.02 {
                                withAnimation(.snappy(duration: 0.2)) {
                                    scale = 1
                                    lastScale = 1
                                    offset = .zero
                                    lastOffset = .zero
                                }
                            }
                        }
                )
                .simultaneousGesture(
                    DragGesture()
                        .onChanged { g in
                            if scale > 1.02 {
                                offset = CGSize(
                                    width: lastOffset.width + g.translation.width,
                                    height: lastOffset.height + g.translation.height
                                )
                            } else {
                                dismissDragY = g.translation.height
                            }
                        }
                        .onEnded { g in
                            if scale > 1.02 {
                                lastOffset = offset
                            } else if abs(g.translation.height) > 95 || abs(g.predictedEndTranslation.height) > 220 {
                                onClose()
                            } else {
                                withAnimation(.snappy(duration: 0.2)) { dismissDragY = 0 }
                            }
                        }
                )
                .onTapGesture(count: 2) {
                    withAnimation(.snappy(duration: 0.22)) {
                        if scale > 1.2 {
                            scale = 1
                            lastScale = 1
                            offset = .zero
                            lastOffset = .zero
                        } else {
                            scale = 2.4
                            lastScale = 2.4
                        }
                    }
                }

            VStack {
                HStack {
                    Spacer()
                    ShareLink(item: Image(uiImage: image), preview: SharePreview("书页插图", image: Image(uiImage: image))) {
                        Image(systemName: "square.and.arrow.up")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(.white)
                            .frame(width: 40, height: 40)
                            .background(.ultraThinMaterial, in: Circle())
                    }
                    Button(action: onClose) {
                        Image(systemName: "xmark")
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(.white)
                            .frame(width: 40, height: 40)
                            .background(.ultraThinMaterial, in: Circle())
                    }
                    .accessibilityLabel("关闭插图")
                }
                .padding(.horizontal, 18)
                .padding(.top, 10)
                Spacer()
            }
        }
    }
}

// MARK: - 3. 贴合纸色的底部注脚浮卡（替代刺眼的系统 alert）

struct ReaderFootnoteCard: View {
    let text: String
    let theme: BookPrefs.Theme
    let onDismiss: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Label("原书注释", systemImage: "text.quote")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(theme.accent)
                Spacer()
                Button(action: onDismiss) {
                    Image(systemName: "xmark")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(theme.ink.opacity(0.6))
                        .frame(width: 26, height: 26)
                        .background(theme.ink.opacity(0.08), in: Circle())
                }
                .buttonStyle(.plain)
            }
            ScrollView {
                Text(text)
                    .font(.system(size: 14.5))
                    .foregroundStyle(theme.ink.opacity(0.92))
                    .lineSpacing(4)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            .frame(maxHeight: 200)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 14)
        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 18, style: .continuous).strokeBorder(theme.hairline, lineWidth: 0.5))
        .shadow(color: .black.opacity(theme.isDark ? 0.42 : 0.14), radius: 20, x: 0, y: 8)
    }
}

// MARK: - 4. Fish Audio 听书浮条与音色管理

struct ReaderTTSVoicesSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.dismiss) private var dismiss
    @Bindable var player: BookTTSPlayer
    let theme: BookPrefs.Theme
    var initialTab: Tab? = nil

    enum Tab: String, CaseIterable { case cast, saved, catalog }
    enum VoiceSlot: String, CaseIterable { case narration, dialogue }

    @State private var tab: Tab = .cast
    @State private var activeSlot: VoiceSlot = .narration
    @State private var expandedRole: String? = nil // "__narrator__", "__dialogue__", or speaker name
    @State private var showAdvanced = false
    @State private var savedLangFilter = "ja"
    @State private var savedCategoryFilter = "all"
    @State private var catalogLang = "ja"
    @State private var catalogTag = "anime"
    @State private var catalogQuery = ""
    @State private var catalogVoices: [BookTTSVoice] = []
    @State private var catalogLoading = false
    @State private var catalogError: String?
    @State private var defaultSavedNotice = false
    @State private var showPronunciations = false

    @State private var newName = ""
    @State private var newRefId = ""
    @State private var newLang = "ja"
    @State private var saving = false
    @State private var formFeedback: String?
    @State private var formIsError = false

    @State private var previewPlayer: AVPlayer?
    @State private var previewAudioPlayer: AVAudioPlayer?
    @State private var previewingID: String?
    @State private var previewLoadingID: String?
    @State private var previewEndObserver: NSObjectProtocol?
    @State private var previewEndTask: Task<Void, Never>?

    private var savedFishList: [BookTTSVoice] {
        life.books.ttsVoices.isEmpty ? BookTTSVoice.builtinPresets : life.books.ttsVoices
    }

    private var edgeList: [BookTTSVoice] {
        life.books.edgeTTSVoices.isEmpty ? BookTTSVoice.edgePresets : life.books.edgeTTSVoices
    }

    private var inlineVoicePool: [BookTTSVoice] {
        let lang = player.currentBookLangCode
        let pool = player.isEdgeEngine ? edgeList : savedFishList
        let filtered = pool.filter { $0.referenceId.isEmpty || $0.lang.lowercased() == lang }
        return filtered.isEmpty ? pool : filtered
    }

    private var availableModels: [String] {
        let m = life.books.ttsModels
        if m.contains("edge-neural") { return m }
        return (m.isEmpty ? ["s3-pro-free", "s2.1-pro-free"] : m) + ["edge-neural"]
    }

    private var effectiveNarrationVoiceId: String {
        BookTTSPlayer.resolveVoiceId(
            for: .narration,
            model: player.model,
            primaryVoice: player.voiceId,
            dualVoice: player.dualVoice,
            dialogueVoice: player.dialogueVoiceId,
            isJapanese: player.isBookJapanese
        )
    }

    private var effectiveDialogueVoiceId: String {
        BookTTSPlayer.resolveVoiceId(
            for: .dialogue,
            model: player.model,
            primaryVoice: player.voiceId,
            dualVoice: true,
            dialogueVoice: player.dialogueVoiceId,
            isJapanese: player.isBookJapanese
        )
    }

    private var selectedVoiceIdForActiveSlot: String {
        if !player.multiVoice && player.dualVoice && activeSlot == .dialogue {
            return effectiveDialogueVoiceId
        }
        return effectiveNarrationVoiceId
    }

    private func displayName(forVoiceId vid: String) -> String {
        let pool = player.isEdgeEngine ? edgeList : savedFishList
        if let hit = pool.first(where: { $0.referenceId == vid }) {
            return hit.name
        }
        return vid.isEmpty ? "默认声线" : String(vid.prefix(8))
    }

    private func assignVoice(_ voiceId: String) {
        stopPreview()
        if !player.multiVoice && player.dualVoice && activeSlot == .dialogue {
            player.setDualVoice(enabled: true, dialogueVoice: voiceId)
        } else {
            let nextModel = voiceId.hasPrefix("irodori:") ? "irodori-v5" : player.model
            player.setVoice(model: nextModel, voiceId: voiceId)
        }
    }

    private func switchEngine(to newModel: String) {
        HibiHaptics.selection()
        stopPreview()
        expandedRole = nil
        let nextPrimary: String
        if newModel == "edge-neural" {
            nextPrimary = player.voiceId.hasSuffix("Neural")
                ? player.voiceId
                : (player.isBookJapanese ? "ja-JP-NanamiNeural" : "zh-CN-XiaoxiaoNeural")
            if tab == .catalog { tab = .saved }
        } else {
            nextPrimary = player.voiceId.hasSuffix("Neural") ? "" : player.voiceId
        }
        player.setVoice(model: newModel, voiceId: nextPrimary)
    }

    private func humanEngineTitle(_ m: String) -> String {
        switch m {
        case "irodori-v5": return "电影感表演"
        case "s3-pro-free": return "高表现力"
        case "s2.1-pro-free": return "自然均衡"
        case "edge-neural": return "极速稳定"
        default: return m
        }
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    Picker("", selection: $tab) {
                        Text("本章角色").tag(Tab.cast)
                        Text("声线库").tag(Tab.saved)
                        if !player.isEdgeEngine {
                            Text("更多声线").tag(Tab.catalog)
                        }
                    }
                    .pickerStyle(.segmented)

                    if tab == .cast {
                        castSection
                    } else if tab == .saved {
                        if player.isEdgeEngine {
                            edgeVoicesSection
                        } else {
                            savedVoicesSection
                        }
                    } else {
                        catalogSection
                    }

                    Rectangle().fill(theme.hairline).frame(height: 0.5)
                    advancedSection
                }
                .padding(20)
            }
            .foregroundStyle(theme.ink)
            .background(theme.paper.ignoresSafeArea())
            .navigationTitle("角色与音色")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button {
                        showPronunciations = true
                    } label: {
                        Label("发音词典", systemImage: "character.bubble")
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("完成") {
                        stopPreview()
                        dismiss()
                    }
                }
            }
            .onAppear {
                let lang = player.currentBookLangCode
                savedLangFilter = lang
                catalogLang = lang
                newLang = lang
                if let initTab = initialTab {
                    tab = initTab
                } else {
                    tab = (player.multiVoice && player.isActive) ? .cast : .saved
                }
            }
            .task {
                await life.fetchTTSVoices()
                _ = await life.fetchTTSPronunciations(bookId: player.activeBook?.id)
            }
            .sheet(isPresented: $showPronunciations) {
                ReaderTTSPronunciationsSheet(player: player, theme: theme)
                    .environment(life)
                    .presentationDetents([.medium, .large])
                    .presentationDragIndicator(.visible)
            }
            .onChange(of: tab) { _, next in
                if next == .catalog && catalogVoices.isEmpty && !player.isEdgeEngine {
                    Task { await loadCatalog() }
                }
            }
            .onDisappear { stopPreview() }
        }
        .preferredColorScheme(theme.isDark ? .dark : .light)
    }

    private func actingPicker(_ label: String, narration: Bool) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(label).font(.subheadline.weight(.medium))
            Picker(label, selection: Binding(
                get: { player.emotionTags ? (narration ? player.narrationLevel : player.dialogueLevel) : 0 },
                set: { player.setActing(narration: narration, level: $0) }
            )) {
                Text("关闭").tag(0)
                Text("克制").tag(1)
                Text("自然").tag(2)
                Text("鲜活").tag(3)
            }
            .pickerStyle(.segmented)
        }
    }

    private var castSection: some View {
        VStack(alignment: .leading, spacing: 14) {
            Toggle(isOn: Binding(
                get: { player.multiVoice },
                set: { enabled in
                    HibiHaptics.selection()
                    player.setMultiVoice(enabled: enabled)
                }
            )) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("多角色自动分声线")
                        .font(.subheadline.weight(.semibold))
                    Text("按本章出场人物自动分角，全书记忆已配声线")
                        .font(.caption)
                        .opacity(0.56)
                }
            }
            .tint(theme.accent)

            if !player.isEdgeEngine {
                actingPicker("旁白感情", narration: true)
                actingPicker("对白感情", narration: false)
            }

            HStack {
                Text("换人停顿").font(.subheadline.weight(.medium))
                Spacer()
                Picker("换人停顿", selection: Binding(get: { player.speakerPauseMs }, set: player.setSpeakerPause)) {
                    ForEach([0, 120, 240, 400, 600], id: \.self) { ms in Text("\(ms) ms").tag(ms) }
                }
                .labelsHidden()
                .tint(theme.accent)
            }

            if !player.multiVoice {
                Toggle(isOn: Binding(
                    get: { player.dualVoice },
                    set: { enabled in
                        HibiHaptics.selection()
                        if !enabled { activeSlot = .narration }
                        let defaultDialogue = enabled && player.dialogueVoiceId.isEmpty
                            ? effectiveDialogueVoiceId
                            : player.dialogueVoiceId
                        player.setDualVoice(enabled: enabled, dialogueVoice: defaultDialogue)
                    }
                )) {
                    Text("旁白 / 对话双声线")
                        .font(.subheadline.weight(.medium))
                }
                .tint(theme.accent)
            }

            Rectangle().fill(theme.hairline).frame(height: 0.5)

            // 旁白（原地展开声线列表）
            expandableRoleRow(
                roleKey: "__narrator__",
                name: "旁白",
                meta: "正文叙述",
                currentVoiceId: effectiveNarrationVoiceId
            ) { voiceId in
                let nextModel = voiceId.hasPrefix("irodori:") ? "irodori-v5" : player.model
                player.setVoice(model: nextModel, voiceId: voiceId)
            }

            if !player.multiVoice && player.dualVoice {
                Rectangle().fill(theme.hairline).frame(height: 0.5)
                expandableRoleRow(
                    roleKey: "__dialogue__",
                    name: "角色对话",
                    meta: "全部人物对白",
                    currentVoiceId: effectiveDialogueVoiceId
                ) { voiceId in
                    player.setDualVoice(enabled: true, dialogueVoice: voiceId)
                }
            }

            if player.multiVoice {
                Rectangle().fill(theme.hairline).frame(height: 0.5)

                HStack {
                    Text("本章出场角色")
                        .font(.subheadline.weight(.semibold))
                    if player.scriptLoading {
                        ProgressView().controlSize(.mini).tint(theme.accent)
                    }
                    Spacer()
                    Button {
                        HibiHaptics.light()
                        player.refreshChapterScript()
                    } label: {
                        Label("重新分角", systemImage: "arrow.clockwise")
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(theme.accent)
                    }
                    .buttonStyle(.plain)
                    .disabled(player.scriptLoading)
                }

                if player.chapterSpeakers.isEmpty {
                    Text(player.scriptLoading ? "正在分析本章对话角色…" : "本章暂无明确角色对白，开播后自动识别")
                        .font(.footnote)
                        .foregroundStyle(theme.ink.opacity(0.56))
                        .padding(.vertical, 4)
                } else {
                    VStack(spacing: 0) {
                        ForEach(Array(player.chapterSpeakers.enumerated()), id: \.element.id) { idx, sp in
                            if idx > 0 { Rectangle().fill(theme.hairline).frame(height: 0.5) }
                            let assigned = player.speakerCast[sp.name] ?? sp.voiceId
                            let metaParts = [sp.lineCount > 0 ? "\(sp.lineCount) 句" : "", sp.trait].filter { !$0.isEmpty }
                            expandableRoleRow(
                                roleKey: sp.name,
                                name: sp.name,
                                meta: metaParts.joined(separator: " · "),
                                currentVoiceId: assigned
                            ) { voiceId in
                                Task { await player.overrideSpeakerVoice(speaker: sp.name, voiceId: voiceId) }
                            }
                        }
                    }

                    if !player.speakerCast.isEmpty {
                        Button(role: .destructive) {
                            HibiHaptics.light()
                            Task { await player.resetBookCast() }
                        } label: {
                            Text("恢复本书默认角色配音")
                                .font(.system(size: 12.5, weight: .medium))
                                .foregroundStyle(theme.ink.opacity(0.6))
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            Rectangle().fill(theme.hairline).frame(height: 0.5)

            // 离线缓存后 3 章 + 设为语种默认（无框扁平两行）
            VStack(spacing: 0) {
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 10) {
                        Image(systemName: player.precaching ? "arrow.down.circle.fill" : "icloud.and.arrow.down")
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(theme.accent)
                        VStack(alignment: .leading, spacing: 2) {
                            Text("离线缓存后 3 章听书")
                                .font(.system(size: 14, weight: .medium))
                            if !player.precacheProgressText.isEmpty {
                                Text(player.precacheProgressText)
                                    .font(.system(size: 11.5).monospacedDigit())
                                    .foregroundStyle(theme.ink.opacity(0.56))
                                    .lineLimit(1)
                            }
                        }
                        Spacer(minLength: 6)
                        if player.precaching {
                            Button("取消") {
                                HibiHaptics.light()
                                player.cancelPrecache()
                            }
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(theme.ink.opacity(0.65))
                            .buttonStyle(.plain)
                        } else {
                            Button {
                                HibiHaptics.selection()
                                player.precacheUpcomingChapters(count: 3)
                            } label: {
                                Text("缓存")
                                    .font(.system(size: 12.5, weight: .semibold))
                                    .foregroundStyle(theme.accent)
                                    .padding(.horizontal, 12)
                                    .frame(height: 28)
                                    .background(theme.accent.opacity(0.14), in: Capsule())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    if player.precaching {
                        ProgressView(value: player.precacheFraction)
                            .tint(theme.accent)
                    }
                }
                .padding(.vertical, 10)

                Rectangle().fill(theme.hairline).frame(height: 0.5)

                Button {
                    HibiHaptics.success()
                    Task {
                        let ok = await player.saveCurrentAsLangDefault()
                        if ok {
                            defaultSavedNotice = true
                            try? await Task.sleep(for: .seconds(2))
                            defaultSavedNotice = false
                        }
                    }
                } label: {
                    HStack(spacing: 8) {
                        Image(systemName: defaultSavedNotice ? "checkmark.circle.fill" : "sparkles")
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(theme.accent)
                        Text(defaultSavedNotice
                             ? "已保存为\(langBadge(player.currentBookLangCode))新书默认方案"
                             : "将当前音色与语速设为\(langBadge(player.currentBookLangCode))默认")
                            .font(.system(size: 13.5, weight: .medium))
                        Spacer()
                    }
                    .padding(.vertical, 10)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
        }
    }

    private func expandableRoleRow(
        roleKey: String,
        name: String,
        meta: String,
        currentVoiceId: String,
        onSelectVoice: @escaping (String) -> Void
    ) -> some View {
        let isExpanded = expandedRole == roleKey
        return VStack(alignment: .leading, spacing: 0) {
            Button {
                HibiHaptics.selection()
                withAnimation(.easeOut(duration: 0.18)) {
                    expandedRole = isExpanded ? nil : roleKey
                }
            } label: {
                HStack(spacing: 10) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(name)
                            .font(.system(size: 15, weight: .semibold))
                            .lineLimit(1)
                        if !meta.isEmpty {
                            Text(meta)
                                .font(.system(size: 12))
                                .opacity(0.56)
                                .lineLimit(1)
                        }
                    }
                    Spacer(minLength: 6)
                    Text(displayName(forVoiceId: currentVoiceId))
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(theme.accent)
                        .lineLimit(1)
                    Image(systemName: isExpanded ? "chevron.up" : "chevron.down")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(theme.ink.opacity(0.35))
                }
                .padding(.vertical, 12)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if isExpanded {
                VStack(spacing: 0) {
                    ForEach(Array(inlineVoicePool.enumerated()), id: \.element.id) { idx, v in
                        if idx > 0 { Rectangle().fill(theme.hairline.opacity(0.6)).frame(height: 0.5) }
                        let picked = currentVoiceId == v.referenceId
                        let isPreviewing = previewingID == v.id
                        HStack(spacing: 10) {
                            Button {
                                HibiHaptics.success()
                                stopPreview()
                                onSelectVoice(v.referenceId)
                                withAnimation(.easeOut(duration: 0.16)) { expandedRole = nil }
                            } label: {
                                HStack(spacing: 9) {
                                    Image(systemName: picked ? "checkmark.circle.fill" : "circle")
                                        .font(.system(size: 16))
                                        .foregroundStyle(picked ? theme.accent : theme.ink.opacity(0.32))
                                    VStack(alignment: .leading, spacing: 1.5) {
                                        Text(v.name)
                                            .font(.system(size: 14, weight: picked ? .semibold : .regular))
                                            .lineLimit(1)
                                        if !v.description.isEmpty {
                                            Text(v.description)
                                                .font(.system(size: 11.5))
                                                .opacity(0.55)
                                                .lineLimit(1)
                                        }
                                    }
                                    Spacer(minLength: 4)
                                }
                                .padding(.vertical, 9)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)

                            if !v.sampleAudio.isEmpty {
                                let isLoadingPreview = previewLoadingID == v.id
                                Button {
                                    HibiHaptics.light()
                                    togglePreview(for: v)
                                } label: {
                                    if isLoadingPreview {
                                        ProgressView().controlSize(.small).tint(theme.accent).frame(width: 32, height: 32)
                                    } else {
                                        Image(systemName: isPreviewing ? "stop.circle.fill" : "play.circle")
                                            .font(.system(size: 20))
                                            .foregroundStyle(isPreviewing ? theme.accent : theme.ink.opacity(0.65))
                                            .frame(width: 32, height: 32)
                                    }
                                }
                                .buttonStyle(.plain)
                                .accessibilityLabel(isPreviewing ? "停止试听" : "试听\(v.name)")
                            }
                        }
                    }
                }
                .padding(.leading, 12)
                .padding(.bottom, 8)
                .transition(.opacity)
            }
        }
    }

    private var edgeVoicesSection: some View {
        let filtered = edgeList.filter { v in
            savedLangFilter == "all" || v.lang.lowercased() == savedLangFilter
        }
        return VStack(alignment: .leading, spacing: 10) {
            langFilterBar
            VStack(spacing: 0) {
                ForEach(Array(filtered.enumerated()), id: \.element.id) { idx, v in
                    if idx > 0 { Rectangle().fill(theme.hairline).frame(height: 0.5) }
                    let isSelected = (selectedVoiceIdForActiveSlot == v.referenceId)
                    let sub = v.description.isEmpty ? langBadge(v.lang) : "\(langBadge(v.lang)) · \(v.description)"
                    voiceRow(voice: v, subtitle: sub, active: isSelected, trailingDelete: nil) {
                        assignVoice(v.referenceId)
                    }
                }
            }
        }
    }

    private var langFilterBar: some View {
        HStack(spacing: 7) {
            ForEach([("all", "全部"), ("ja", "日语"), ("zh", "中文"), ("en", "英语")], id: \.0) { code, label in
                let active = savedLangFilter == code
                Button {
                    HibiHaptics.selection()
                    savedLangFilter = code
                } label: {
                    Text(label)
                        .font(.system(size: 12.5, weight: active ? .semibold : .regular))
                        .foregroundStyle(active ? theme.paper : theme.ink.opacity(0.8))
                        .padding(.horizontal, 12)
                        .frame(height: 28)
                        .background(active ? theme.ink : theme.ink.opacity(theme.isDark ? 0.10 : 0.06), in: Capsule())
                }
                .buttonStyle(.plain)
            }
            Spacer()
        }
    }

    private var categoryFilterBar: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                ForEach([
                    ("all", "全部"),
                    ("anime", "二次元角色"),
                    ("narration", "文学旁白"),
                    ("supporting", "男声配角"),
                    ("pool", "优选配音池"),
                    ("custom", "我的收藏"),
                ], id: \.0) { code, label in
                    let active = savedCategoryFilter == code
                    Button {
                        HibiHaptics.selection()
                        savedCategoryFilter = code
                    } label: {
                        Text(label)
                            .font(.system(size: 12, weight: active ? .semibold : .regular))
                            .foregroundStyle(active ? theme.accent : theme.ink.opacity(0.68))
                            .padding(.horizontal, 10)
                            .frame(height: 26)
                            .background(active ? theme.accent.opacity(0.15) : theme.ink.opacity(theme.isDark ? 0.08 : 0.05), in: Capsule())
                    }
                    .buttonStyle(.plain)
                }
            }
        }
    }

    private var savedVoicesSection: some View {
        let castPool = Set(life.books.ttsDefaults.castPool)
        let filtered = savedFishList.filter { v in
            let langOK = (savedLangFilter == "all") || v.referenceId.isEmpty || v.lang.lowercased() == savedLangFilter
            guard langOK else { return false }
            switch savedCategoryFilter {
            case "all": return true
            case "custom": return !v.builtin && !v.referenceId.hasPrefix("irodori:") && v.provider != "irodori-v5"
            case "pool": return !v.referenceId.isEmpty && castPool.contains(v.referenceId)
            default: return v.category.lowercased() == savedCategoryFilter
            }
        }
        return VStack(alignment: .leading, spacing: 10) {
            langFilterBar
            categoryFilterBar

            if filtered.isEmpty {
                Text(savedCategoryFilter == "pool" ? "点星标把喜欢的声线加入优选池，分角时会优先选用" : "该分类下暂无声线")
                    .font(.footnote)
                    .foregroundStyle(theme.ink.opacity(0.56))
                    .padding(.vertical, 8)
            } else {
                VStack(spacing: 0) {
                    ForEach(Array(filtered.enumerated()), id: \.element.id) { idx, v in
                        if idx > 0 { Rectangle().fill(theme.hairline).frame(height: 0.5) }
                        let isSelected = (selectedVoiceIdForActiveSlot == v.referenceId)
                        let sub = v.description.isEmpty
                            ? (v.referenceId.isEmpty ? "自动匹配" : langBadge(v.lang))
                            : (v.referenceId.isEmpty ? v.description : "\(langBadge(v.lang)) · \(v.description)")
                        let inPool = !v.referenceId.isEmpty && castPool.contains(v.referenceId)
                        voiceRow(
                            voice: v,
                            subtitle: sub,
                            active: isSelected,
                            showPoolStar: !v.referenceId.isEmpty,
                            inCastPool: inPool,
                            trailingDelete: (!v.builtin && !v.referenceId.isEmpty && !v.referenceId.hasPrefix("irodori:") && v.provider != "irodori-v5") ? {
                                Task {
                                    if await life.deleteTTSVoice(referenceId: v.referenceId) {
                                        if player.voiceId == v.referenceId {
                                            player.setVoice(model: player.model, voiceId: "")
                                        }
                                        if player.dialogueVoiceId == v.referenceId {
                                            player.setDualVoice(enabled: player.dualVoice, dialogueVoice: "")
                                        }
                                    }
                                }
                            } : nil
                        ) {
                            assignVoice(v.referenceId)
                        }
                    }
                }
            }
        }
    }

    private var catalogSection: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 7) {
                ForEach([("ja", "日语"), ("zh", "中文"), ("en", "英语")], id: \.0) { code, label in
                    let active = catalogLang == code
                    Button {
                        HibiHaptics.selection()
                        catalogLang = code
                        Task { await loadCatalog() }
                    } label: {
                        Text(label)
                            .font(.system(size: 12.5, weight: active ? .semibold : .regular))
                            .foregroundStyle(active ? theme.paper : theme.ink.opacity(0.8))
                            .padding(.horizontal, 12)
                            .frame(height: 28)
                            .background(active ? theme.ink : theme.ink.opacity(theme.isDark ? 0.10 : 0.06), in: Capsule())
                    }
                    .buttonStyle(.plain)
                }
                Spacer(minLength: 4)
                ForEach([("anime", "二次元"), ("narration", "朗读")], id: \.0) { tcode, tlabel in
                    let active = catalogTag == tcode
                    Button {
                        HibiHaptics.selection()
                        catalogTag = tcode
                        Task { await loadCatalog() }
                    } label: {
                        Text(tlabel)
                            .font(.system(size: 12, weight: active ? .semibold : .regular))
                            .foregroundStyle(active ? theme.accent : theme.ink.opacity(0.68))
                            .padding(.horizontal, 10)
                            .frame(height: 28)
                            .background(active ? theme.accent.opacity(0.16) : theme.ink.opacity(theme.isDark ? 0.08 : 0.05), in: Capsule())
                    }
                    .buttonStyle(.plain)
                }
            }

            HStack(spacing: 8) {
                Image(systemName: "magnifyingglass").opacity(0.55)
                TextField("搜索声优或风格（如：女声 / 播音）", text: $catalogQuery)
                    .submitLabel(.search)
                    .onSubmit { Task { await loadCatalog() } }
                if !catalogQuery.isEmpty {
                    Button {
                        catalogQuery = ""
                        Task { await loadCatalog() }
                    } label: {
                        Image(systemName: "xmark.circle.fill").opacity(0.5)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 12)
            .frame(height: 38)
            .background(theme.ink.opacity(theme.isDark ? 0.10 : 0.055), in: Capsule())

            if catalogLoading {
                HStack {
                    Spacer()
                    ProgressView().tint(theme.accent).padding(.vertical, 24)
                    Spacer()
                }
            } else if let err = catalogError {
                Text(err)
                    .font(.footnote)
                    .opacity(0.65)
                    .padding(.vertical, 8)
            } else if catalogVoices.isEmpty {
                Text("没找到匹配的声线，换个词试试")
                    .font(.footnote)
                    .opacity(0.65)
                    .padding(.vertical, 8)
            } else {
                VStack(spacing: 0) {
                    ForEach(Array(catalogVoices.enumerated()), id: \.element.id) { idx, v in
                        if idx > 0 { Rectangle().fill(theme.hairline).frame(height: 0.5) }
                        let isSelected = (selectedVoiceIdForActiveSlot == v.referenceId && !v.referenceId.isEmpty)
                        let sub = v.description.isEmpty ? langBadge(v.lang) : v.description
                        voiceRow(voice: v, subtitle: sub, active: isSelected, trailingDelete: nil) {
                            assignVoice(v.referenceId)
                            Task {
                                _ = await life.addTTSVoice(
                                    name: v.name,
                                    referenceId: v.referenceId,
                                    lang: v.lang,
                                    description: v.description,
                                    sampleAudio: v.sampleAudio
                                )
                            }
                        }
                    }
                }
            }
        }
    }

    private var advancedSection: some View {
        DisclosureGroup(isExpanded: $showAdvanced) {
            VStack(alignment: .leading, spacing: 14) {
                VStack(alignment: .leading, spacing: 8) {
                    Text("朗读质感")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(theme.ink.opacity(0.6))
                    HStack(spacing: 7) {
                        ForEach(availableModels, id: \.self) { m in
                            let active = player.model == m
                            Button {
                                switchEngine(to: m)
                            } label: {
                                Text(humanEngineTitle(m))
                                    .font(.system(size: 12.5, weight: active ? .semibold : .regular))
                                    .foregroundStyle(active ? theme.paper : theme.ink)
                                    .frame(maxWidth: .infinity)
                                    .frame(height: 34)
                                    .background(active ? theme.ink : theme.ink.opacity(theme.isDark ? 0.10 : 0.06), in: Capsule())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }

                if !player.isEdgeEngine {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("导入自定义声线")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(theme.ink.opacity(0.6))
                        TextField("声线名称（如：日语沉静男声）", text: $newName)
                            .font(.subheadline)
                            .padding(.horizontal, 12)
                            .frame(height: 38)
                            .background(theme.ink.opacity(theme.isDark ? 0.08 : 0.05), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        TextField("粘贴声线链接或编号", text: $newRefId)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                            .font(.subheadline)
                            .padding(.horizontal, 12)
                            .frame(height: 38)
                            .background(theme.ink.opacity(theme.isDark ? 0.08 : 0.05), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        HStack {
                            ReaderPillPicker(
                                values: ["ja", "zh", "en"],
                                selection: newLang,
                                theme: theme,
                                label: { $0 == "ja" ? "日语" : ($0 == "zh" ? "中文" : "英语") }
                            ) { newLang = $0 }
                            Button {
                                let cleanName = newName.trimmingCharacters(in: .whitespacesAndNewlines)
                                let cleanRef = newRefId.trimmingCharacters(in: .whitespacesAndNewlines)
                                guard !cleanName.isEmpty, !cleanRef.isEmpty else { return }
                                saving = true
                                formFeedback = nil
                                Task {
                                    let res = await life.addTTSVoice(name: cleanName, referenceId: cleanRef, lang: newLang)
                                    saving = false
                                    if res.ok {
                                        formIsError = false
                                        formFeedback = "已添加并切换到「\(cleanName)」"
                                        assignVoice(res.resolvedId)
                                        newName = ""
                                        newRefId = ""
                                        HibiHaptics.success()
                                    } else {
                                        formIsError = true
                                        formFeedback = res.error ?? "添加失败，请检查网络连接"
                                    }
                                }
                            } label: {
                                Group {
                                    if saving { ProgressView().controlSize(.small).tint(theme.paper) } else { Text("添加并使用") }
                                }
                                .font(.subheadline.weight(.semibold))
                                .foregroundStyle(theme.paper)
                                .padding(.horizontal, 16)
                                .frame(height: 36)
                                .background(theme.ink, in: Capsule())
                            }
                            .buttonStyle(.plain)
                            .disabled(saving || newName.trimmingCharacters(in: .whitespaces).isEmpty || newRefId.trimmingCharacters(in: .whitespaces).isEmpty)
                        }
                        if let fb = formFeedback {
                            Text(fb)
                                .font(.caption)
                                .foregroundStyle(formIsError ? Color.red.opacity(0.85) : theme.accent)
                        }
                    }
                }
            }
            .padding(.top, 12)
        } label: {
            HStack {
                Text("高级选项")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(theme.ink.opacity(0.72))
                Spacer()
                Text(humanEngineTitle(player.model))
                    .font(.caption)
                    .foregroundStyle(theme.ink.opacity(0.45))
            }
        }
        .tint(theme.ink.opacity(0.5))
    }

    private func voiceRow(
        voice: BookTTSVoice,
        subtitle: String,
        active: Bool,
        showPoolStar: Bool = false,
        inCastPool: Bool = false,
        trailingDelete: (() -> Void)?,
        onTap: @escaping () -> Void
    ) -> some View {
        let isPreviewing = (previewingID == voice.id)
        return HStack(spacing: 8) {
            Button {
                HibiHaptics.selection()
                onTap()
            } label: {
                HStack(spacing: 10) {
                    Image(systemName: active ? "checkmark.circle.fill" : "circle")
                        .font(.system(size: 18))
                        .foregroundStyle(active ? theme.accent : theme.ink.opacity(0.32))
                    VStack(alignment: .leading, spacing: 2) {
                        Text(voice.name)
                            .font(.system(size: 14.5, weight: active ? .semibold : .regular))
                            .lineLimit(1)
                        Text(subtitle)
                            .font(.system(size: 11.5))
                            .opacity(0.58)
                            .lineLimit(2)
                    }
                    Spacer(minLength: 4)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if showPoolStar {
                Button {
                    HibiHaptics.light()
                    Task { await player.toggleVoiceInCastPool(voice.referenceId) }
                } label: {
                    Image(systemName: inCastPool ? "star.fill" : "star")
                        .font(.system(size: 14.5))
                        .foregroundStyle(inCastPool ? theme.accent : theme.ink.opacity(0.30))
                        .frame(width: 28, height: 32)
                }
                .buttonStyle(.plain)
                .accessibilityLabel(inCastPool ? "移出优选配音池" : "加入优选配音池")
            }

            if !voice.sampleAudio.isEmpty {
                let isLoadingPreview = (previewLoadingID == voice.id)
                Button {
                    HibiHaptics.light()
                    togglePreview(for: voice)
                } label: {
                    if isLoadingPreview {
                        ProgressView().controlSize(.small).tint(theme.accent).frame(width: 32, height: 32)
                    } else {
                        Image(systemName: isPreviewing ? "stop.circle.fill" : "play.circle")
                            .font(.system(size: 21))
                            .foregroundStyle(isPreviewing ? theme.accent : theme.ink.opacity(0.65))
                            .frame(width: 32, height: 32)
                    }
                }
                .buttonStyle(.plain)
                .accessibilityLabel(isPreviewing ? "停止试听" : "试听\(voice.name)")
            }

            if let trailingDelete {
                Button(role: .destructive, action: trailingDelete) {
                    Image(systemName: "trash")
                        .font(.system(size: 13))
                        .frame(width: 28, height: 28)
                }
                .buttonStyle(.plain)
                .opacity(0.6)
                .accessibilityLabel("删除\(voice.name)")
            }
        }
        .padding(.vertical, 11)
    }

    private func togglePreview(for voice: BookTTSVoice) {
        if previewingID == voice.id || previewLoadingID == voice.id {
            stopPreview()
            return
        }
        stopPreview()
        if player.isPlaying { player.pause() }
        try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .spokenAudio, options: [.allowBluetoothA2DP])
        try? AVAudioSession.sharedInstance().setActive(true)

        if voice.sampleAudio.hasPrefix("/") {
            let targetID = voice.id
            let path = voice.sampleAudio
            previewLoadingID = targetID
            previewEndTask = Task {
                defer {
                    if previewLoadingID == targetID { previewLoadingID = nil }
                }
                guard let data = try? await life.fetchTTSPreview(path: path), !Task.isCancelled, data.count > 128 else {
                    return
                }
                guard let av = try? AVAudioPlayer(data: data) else { return }
                av.prepareToPlay()
                previewAudioPlayer = av
                previewingID = targetID
                av.play()
                let waitMs = Int((av.duration * 1000.0).rounded()) + 120
                try? await Task.sleep(for: .milliseconds(max(400, waitMs)))
                if !Task.isCancelled && previewingID == targetID {
                    previewingID = nil
                    previewAudioPlayer = nil
                }
            }
            return
        }

        guard let url = URL(string: voice.sampleAudio) else { return }
        let item = AVPlayerItem(url: url)
        let av = AVPlayer(playerItem: item)
        previewPlayer = av
        previewingID = voice.id
        previewEndObserver = NotificationCenter.default.addObserver(
            forName: .AVPlayerItemDidPlayToEndTime,
            object: item,
            queue: .main
        ) { _ in
            Task { @MainActor in
                previewingID = nil
                previewPlayer = nil
            }
        }
        av.play()
    }

    private func stopPreview() {
        previewEndTask?.cancel()
        previewEndTask = nil
        previewAudioPlayer?.stop()
        previewAudioPlayer = nil
        previewPlayer?.pause()
        previewPlayer = nil
        previewingID = nil
        previewLoadingID = nil
        if let obs = previewEndObserver {
            NotificationCenter.default.removeObserver(obs)
            previewEndObserver = nil
        }
    }

    private func loadCatalog() async {
        catalogLoading = true
        catalogError = nil
        defer { catalogLoading = false }
        do {
            catalogVoices = try await life.fetchTTSCatalog(query: catalogQuery, lang: catalogLang, tag: catalogTag)
        } catch {
            catalogError = "加载 Fish Audio 音色库失败：\(error.localizedDescription)"
        }
    }

    private func langBadge(_ code: String) -> String {
        switch code.lowercased() {
        case "ja": "日语"
        case "zh": "中文"
        case "en": "英语"
        default: "多语"
        }
    }
}

// MARK: - 5. 书籍信息与封面编辑（书名 / 作者 / 阅读状态 / 书架标签 / 自定义封面）

struct BookMetadataEditSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss

    let book: LibraryBook
    @State private var title: String
    @State private var authors: String
    @State private var status: String
    @State private var tagsText: String
    @State private var pickedPhoto: PhotosPickerItem?
    @State private var previewCover: UIImage?
    @State private var pickedCoverData: Data?
    @State private var saving = false

    init(book: LibraryBook) {
        self.book = book
        _title = State(initialValue: book.title)
        _authors = State(initialValue: book.authors)
        _status = State(initialValue: book.readingStatus)
        _tagsText = State(initialValue: book.shelfTags.joined(separator: " "))
    }

    private var existingShelfTags: [String] {
        var seen = Set<String>()
        var out: [String] = []
        for b in life.books.library {
            for t in b.shelfTags where !t.isEmpty && seen.insert(t).inserted {
                out.append(t)
            }
        }
        return out
    }

    private var currentTags: [String] {
        tagsText
            .components(separatedBy: CharacterSet(charactersIn: " ,，、"))
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
    }

    private func toggleTag(_ tag: String) {
        HibiHaptics.selection()
        var list = currentTags
        if let idx = list.firstIndex(of: tag) {
            list.remove(at: idx)
        } else {
            list.append(tag)
        }
        tagsText = list.joined(separator: " ")
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("封面") {
                    HStack(spacing: 16) {
                        Group {
                            if let previewCover {
                                Image(uiImage: previewCover).resizable().scaledToFill()
                            } else {
                                BookCoverView(book: book)
                            }
                        }
                        .frame(width: 68, height: 102)
                        .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))

                        PhotosPicker(selection: $pickedPhoto, matching: .images) {
                            Label("从相册更换封面", systemImage: "photo")
                        }
                    }
                    .padding(.vertical, 4)
                }

                Section("书目信息") {
                    TextField("书名", text: $title)
                    TextField("作者", text: $authors)
                }

                Section("书架状态") {
                    Picker("状态", selection: $status) {
                        Text("在读").tag("reading")
                        Text("已读").tag("finished")
                        Text("想读").tag("want")
                    }
                    .pickerStyle(.segmented)
                }

                Section("标签") {
                    TextField("输入标签，空格或逗号分隔", text: $tagsText)
                    if !existingShelfTags.isEmpty {
                        let activeSet = Set(currentTags)
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 7) {
                                ForEach(existingShelfTags, id: \.self) { tag in
                                    let active = activeSet.contains(tag)
                                    Button {
                                        toggleTag(tag)
                                    } label: {
                                        Text(tag)
                                            .font(.caption.weight(active ? .semibold : .regular))
                                            .foregroundStyle(active ? ShuxiTheme.primaryButtonFg : ShuxiTheme.secondary)
                                            .padding(.horizontal, 11)
                                            .frame(height: 30)
                                            .background(active ? ShuxiTheme.primaryButtonBg : ShuxiTheme.surfaceSubtle, in: Capsule())
                                    }
                                    .buttonStyle(.plain)
                                }
                            }
                            .padding(.vertical, 2)
                        }
                    }
                }
            }
            .navigationTitle("编辑书目")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("取消") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button(saving ? "保存中…" : "保存") {
                        saving = true
                        Task {
                            let tags = currentTags
                            _ = await life.updateBookMetadata(
                                bookId: book.id,
                                title: title.trimmingCharacters(in: .whitespacesAndNewlines),
                                authors: authors.trimmingCharacters(in: .whitespacesAndNewlines),
                                readingStatus: status,
                                shelfTags: tags
                            )
                            if let jpg = pickedCoverData {
                                _ = await life.uploadBookCover(bookId: book.id, jpegData: jpg)
                            }
                            saving = false
                            dismiss()
                        }
                    }
                    .disabled(saving || title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .onChange(of: pickedPhoto) { _, item in
                guard let item else { return }
                Task {
                    if let raw = try? await item.loadTransferable(type: Data.self),
                       let img = UIImage(data: raw),
                       let jpg = BookSpotlightIndexer.resizedJPEG(img, maxEdge: 1000) {
                        previewCover = UIImage(data: jpg)
                        pickedCoverData = jpg
                    }
                }
            }
        }
    }
}

// MARK: - 6. 跨书全局笔记（按书/按色筛选、编辑删除、Markdown 导出、暖纸金句图）与无框阅读统计

struct BooksNotesAndStatsSheet: View {
    @Environment(ShuxiModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.dismiss) private var dismiss

    var embeddedInTab: Bool = false
    /// 传入外部回跳钩子时由外层 `.sheet(onDismiss:)` 承接，避免同帧关闭 Sheet + 打开阅读器导致吞窗。
    var onRequestOpenBook: ((Int, String?) -> Void)? = nil

    enum Mode: String, CaseIterable { case notes, stats }
    @State private var mode: Mode = .notes
    @State private var query = ""
    @State private var selectedColor = ""
    @State private var selectedBookId: Int = 0
    @State private var notes: [BookGlobalNote] = []
    @State private var loadingNotes = false
    @State private var notesUnavailable = false
    @State private var showingOfflineNotes = false
    @State private var stats: BookReadingStats?
    @State private var loadingStats = false
    @State private var quoteCardNote: BookGlobalNote?
    @State private var editingNote: BookGlobalNote?
    @State private var copiedToast = false

    private var availableBooks: [(id: Int, title: String)] {
        var seen = Set<Int>()
        var out: [(Int, String)] = []
        for b in life.books.library where b.id > 0 {
            if seen.insert(b.id).inserted { out.append((b.id, b.displayTitle)) }
        }
        for n in notes where n.bookId > 0 {
            if seen.insert(n.bookId).inserted { out.append((n.bookId, n.bookTitle.isEmpty ? "未命名 #\(n.bookId)" : n.bookTitle)) }
        }
        return out
    }

    private var selectedBookTitle: String {
        if selectedBookId == 0 { return "全部书籍" }
        return availableBooks.first(where: { $0.id == selectedBookId })?.title ?? "按书筛选"
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                Picker("", selection: $mode) {
                    Text("全部笔记").tag(Mode.notes)
                    Text("阅读统计").tag(Mode.stats)
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .padding(.horizontal, 18)
                .padding(.top, 4)
                .padding(.bottom, 10)

                if mode == .notes {
                    notesView
                } else {
                    statsView
                }
            }
            .background(palette.canvas.ignoresSafeArea())
            .navigationTitle(mode == .notes ? "笔记" : "阅读统计")
            .navigationBarTitleDisplayMode(embeddedInTab ? .large : .inline)
            .searchable(
                text: $query,
                placement: .navigationBarDrawer(displayMode: .automatic),
                prompt: "搜索划线与想法"
            )
            .toolbar {
                if !embeddedInTab {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("关闭") { dismiss() }
                    }
                }
                if mode == .notes && !notes.isEmpty {
                    ToolbarItem(placement: .topBarTrailing) {
                        Button {
                            Task {
                                let bid = selectedBookId > 0 ? selectedBookId : nil
                                if let md = await life.fetchAllBookNotesMarkdown(query: query, bookId: bid), !md.isEmpty {
                                    UIPasteboard.general.string = md
                                    copiedToast = true
                                    HibiHaptics.success()
                                    try? await Task.sleep(for: .seconds(2))
                                    copiedToast = false
                                }
                            }
                        } label: {
                            Label(copiedToast ? "已复制" : "导出", systemImage: copiedToast ? "checkmark" : "square.and.arrow.up")
                                .font(.footnote.weight(.medium))
                        }
                    }
                }
            }
            .task(id: "\(query)|\(selectedColor)|\(selectedBookId)") {
                if !query.isEmpty {
                    try? await Task.sleep(for: .milliseconds(220))
                    if Task.isCancelled { return }
                }
                await reloadNotes()
            }
            .onChange(of: mode) { _, next in
                if next == .stats && stats == nil {
                    Task { await reloadStats() }
                }
            }
            .sheet(item: $quoteCardNote) { item in
                BookQuoteCardPreviewSheet(note: item)
                    .presentationDetents([.medium, .large])
                    .presentationDragIndicator(.visible)
            }
            .sheet(item: $editingNote) { item in
                BookGlobalNoteEditorSheet(note: item) { newNote, newColor in
                    Task {
                        do {
                            _ = try await life.updateBookHighlight(
                                bookId: item.bookId,
                                highlightId: item.id,
                                note: newNote,
                                color: newColor
                            )
                            editingNote = nil
                            HibiHaptics.success()
                            life.showNotice("已更新笔记")
                            await reloadNotes()
                        } catch {
                            life.showNotice("保存失败：\(error.localizedDescription)")
                        }
                    }
                } onDelete: {
                    Task {
                        do {
                            try await life.deleteBookHighlight(bookId: item.bookId, highlightId: item.id)
                            editingNote = nil
                            HibiHaptics.warning()
                            life.showNotice("已删除划线")
                            await reloadNotes()
                        } catch {
                            life.showNotice("删除失败：\(error.localizedDescription)")
                        }
                    }
                }
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
            }
        }
    }

    private var notesFilterBar: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                Menu {
                    Picker("按书筛选", selection: $selectedBookId) {
                        Text("全部书籍").tag(0)
                        ForEach(availableBooks, id: \.id) { b in
                            Text(b.title).tag(b.id)
                        }
                    }
                } label: {
                    HStack(spacing: 4) {
                        Text(selectedBookTitle)
                            .font(.caption.weight(selectedBookId == 0 ? .medium : .semibold))
                            .lineLimit(1)
                        Image(systemName: "chevron.down")
                            .font(.system(size: 9.5, weight: .semibold))
                    }
                    .foregroundStyle(selectedBookId == 0 ? ShuxiTheme.primary : ShuxiTheme.primaryButtonFg)
                    .padding(.horizontal, 11)
                    .frame(height: 30)
                    .background(selectedBookId == 0 ? ShuxiTheme.surfaceSubtle : ShuxiTheme.primaryButtonBg, in: Capsule())
                }

                colorFilterChip("", label: "全色")
                ForEach(BookHighlight.colors, id: \.self) { color in
                    colorFilterChip(color, label: nil)
                }
            }
            .padding(.horizontal, 18)
            .padding(.bottom, 8)
        }
    }

    private func colorFilterChip(_ color: String, label: String?) -> some View {
        let active = selectedColor == color
        return Button {
            HibiHaptics.selection()
            selectedColor = color
        } label: {
            if let label {
                Text(label)
                    .font(.caption.weight(active ? .semibold : .regular))
                    .foregroundStyle(active ? ShuxiTheme.primaryButtonFg : ShuxiTheme.secondary)
                    .padding(.horizontal, 10)
                    .frame(height: 30)
                    .background(active ? ShuxiTheme.primaryButtonBg : ShuxiTheme.surfaceSubtle, in: Capsule())
            } else {
                Circle()
                    .fill(BookHighlightPalette.color(color))
                    .frame(width: 18, height: 18)
                    .overlay {
                        if active {
                            Circle().strokeBorder(ShuxiTheme.primary, lineWidth: 2).padding(-3)
                        }
                    }
                    .frame(width: 30, height: 30)
            }
        }
        .buttonStyle(.plain)
    }

    private var notesView: some View {
        VStack(spacing: 0) {
            notesFilterBar

            if showingOfflineNotes && !notes.isEmpty {
                HStack(spacing: 6) {
                    Image(systemName: "icloud.slash").font(.caption)
                    Text("当前离线，显示本机已缓存的笔记")
                        .hkFont(12)
                    Spacer()
                }
                .foregroundStyle(palette.inkMuted)
                .padding(.horizontal, 18)
                .padding(.bottom, 6)
            }

            if loadingNotes && notes.isEmpty {
                Spacer(); ProgressView(); Spacer()
            } else if notes.isEmpty && notesUnavailable {
                ContentUnavailableView {
                    Label("未能加载笔记", systemImage: "icloud.slash")
                } actions: {
                    Button("重试") { Task { await reloadNotes() } }
                }
            } else if notes.isEmpty {
                if query.isEmpty && selectedColor.isEmpty && selectedBookId == 0 {
                    ContentUnavailableView("还没有笔记", systemImage: "highlighter",
                                           description: Text("阅读时长按选中文字，就可以划线或写想法。"))
                } else {
                    ContentUnavailableView {
                        Label("没有匹配的笔记", systemImage: "magnifyingglass")
                    } actions: {
                        Button("重置筛选") {
                            query = ""
                            selectedColor = ""
                            selectedBookId = 0
                        }
                    }
                }
            } else {
                List(notes) { item in
                    VStack(alignment: .leading, spacing: 8) {
                        HStack(spacing: 6) {
                            Text("《\(item.bookTitle.isEmpty ? "未命名" : item.bookTitle)》")
                                .hkFont(12.5, .semibold)
                                .foregroundStyle(palette.inkSecondary)
                                .lineLimit(1)
                            if !item.chapterTitle.isEmpty {
                                Text("· \(item.chapterTitle)")
                                    .hkFont(12)
                                    .foregroundStyle(palette.inkMuted)
                                    .lineLimit(1)
                            }
                            Spacer()
                            Button {
                                quoteCardNote = item
                            } label: {
                                Image(systemName: "square.and.arrow.up")
                                    .font(.system(size: 13))
                                    .foregroundStyle(palette.inkMuted)
                                    .frame(width: 28, height: 28)
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("生成金句图")
                        }

                        HStack(alignment: .top, spacing: 11) {
                            RoundedRectangle(cornerRadius: 1.5)
                                .fill(BookHighlightPalette.color(item.color))
                                .frame(width: 3)
                            VStack(alignment: .leading, spacing: 6) {
                                Text(item.quote)
                                    .hkFont(15, .regular, design: .serif)
                                    .foregroundStyle(palette.inkPrimary)
                                    .lineSpacing(3.5)
                                if !item.note.isEmpty {
                                    Text(item.note)
                                        .hkFont(13.5)
                                        .foregroundStyle(palette.inkSecondary)
                                        .lineSpacing(2.5)
                                }
                            }
                        }
                    }
                    .padding(.vertical, 8)
                    .listRowBackground(Color.clear)
                    .contentShape(Rectangle())
                    .onTapGesture {
                        jumpBackToBook(id: item.bookId, cfi: item.cfi)
                    }
                    .swipeActions(edge: .trailing, allowsFullSwipe: false) {
                        Button(role: .destructive) {
                            Task {
                                do {
                                    try await life.deleteBookHighlight(bookId: item.bookId, highlightId: item.id)
                                    HibiHaptics.warning()
                                    await reloadNotes()
                                } catch {
                                    life.showNotice("删除失败：\(error.localizedDescription)")
                                }
                            }
                        } label: {
                            Label("删除", systemImage: "trash")
                        }
                        Button {
                            editingNote = item
                        } label: {
                            Label("编辑", systemImage: "pencil")
                        }
                        .tint(ShuxiTheme.accent)
                    }
                    .contextMenu {
                        Button("回到原文", systemImage: "arrow.up.right") {
                            jumpBackToBook(id: item.bookId, cfi: item.cfi)
                        }
                        Button("编辑想法与颜色", systemImage: "pencil") { editingNote = item }
                        Button("生成金句图", systemImage: "square.and.arrow.up") { quoteCardNote = item }
                        Button("复制摘录", systemImage: "doc.on.doc") {
                            UIPasteboard.general.string = item.quote
                            HibiHaptics.success()
                            life.showNotice("已复制摘录")
                        }
                        Divider()
                        Button("删除划线", systemImage: "trash", role: .destructive) {
                            Task {
                                do {
                                    try await life.deleteBookHighlight(bookId: item.bookId, highlightId: item.id)
                                    HibiHaptics.warning()
                                    await reloadNotes()
                                } catch {
                                    life.showNotice("删除失败：\(error.localizedDescription)")
                                }
                            }
                        }
                    }
                }
                .listStyle(.plain)
                .scrollContentBackground(.hidden)
                .refreshable { await reloadNotes() }
            }
        }
    }

    private var statsView: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                if loadingStats && stats == nil {
                    ProgressView().frame(maxWidth: .infinity).padding(.top, 48)
                } else if let s = stats {
                    BookReadingInsightsContentView(stats: s) { bookId in
                        jumpBackToBook(id: bookId, cfi: nil)
                    }
                } else {
                    let shelf = life.books.library
                    if !shelf.isEmpty {
                        VStack(alignment: .leading, spacing: 14) {
                            Text("本机书架概览")
                                .hkFont(15, .semibold)
                                .foregroundStyle(palette.inkPrimary)
                            HStack(alignment: .top, spacing: 20) {
                                offlineMetric(ReadingHeatmapData.formatDurationShort(shelf.reduce(0) { $0 + $1.reading.totalSeconds }), "累计阅读")
                                offlineMetric("\(shelf.filter { $0.readingStatus == "finished" }.count) 本", "已读完")
                                offlineMetric("\(shelf.reduce(0) { $0 + $1.reading.highlightsCount }) 条", "划线笔记")
                            }
                            Rectangle().fill(ShuxiTheme.hairline).frame(height: 0.5)
                        }
                    }
                    HStack {
                        Label("未能同步最新统计", systemImage: "icloud.slash")
                            .font(.subheadline).foregroundStyle(.secondary)
                        Spacer()
                        Button("重试") { Task { await reloadStats() } }
                            .foregroundStyle(ShuxiTheme.accent)
                    }
                }
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 16)
        }
        .refreshable { await reloadStats() }
    }

    private func offlineMetric(_ val: String, _ label: String) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(val)
                .hkFont(22, .bold, mono: true)
                .foregroundStyle(palette.inkPrimary)
            Text(label)
                .hkFont(11.5)
                .foregroundStyle(palette.inkMuted)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func jumpBackToBook(id bookId: Int, cfi: String?) {
        if let onRequestOpenBook {
            onRequestOpenBook(bookId, cfi)
            if !embeddedInTab { dismiss() }
            return
        }
        if embeddedInTab {
            life.openBook(id: bookId, jumpToCFI: cfi)
            return
        }
        dismiss()
        let model = life
        Task { @MainActor in
            try? await Task.sleep(for: .milliseconds(360))
            model.openBook(id: bookId, jumpToCFI: cfi)
        }
    }

    private func reloadNotes() async {
        loadingNotes = true
        defer { loadingNotes = false }
        let bid = selectedBookId > 0 ? selectedBookId : nil
        if let result = await life.fetchAllBookNotes(query: query, bookId: bid, color: selectedColor) {
            notes = result
            notesUnavailable = false
            showingOfflineNotes = false
        } else {
            let cached = life.cachedGlobalNotes(query: query, bookId: bid, color: selectedColor)
            if !cached.isEmpty {
                notes = cached
                notesUnavailable = false
                showingOfflineNotes = true
            } else {
                notesUnavailable = true
                showingOfflineNotes = false
            }
        }
    }

    private func reloadStats() async {
        loadingStats = true
        defer { loadingStats = false }
        stats = await life.fetchBookReadingStats(days: 365)
    }
}

private struct BookGlobalNoteEditorSheet: View {
    @Environment(\.dismiss) private var dismiss
    let note: BookGlobalNote
    let onSave: (String, String) -> Void
    let onDelete: () -> Void

    @State private var text: String
    @State private var color: String
    @State private var confirmingDelete = false

    init(note: BookGlobalNote, onSave: @escaping (String, String) -> Void, onDelete: @escaping () -> Void) {
        self.note = note
        self.onSave = onSave
        self.onDelete = onDelete
        _text = State(initialValue: note.note)
        _color = State(initialValue: BookHighlight.normalizedColor(note.color))
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    HStack(alignment: .top, spacing: 12) {
                        RoundedRectangle(cornerRadius: 1.5)
                            .fill(BookHighlightPalette.color(color))
                            .frame(width: 3)
                        Text(note.quote)
                            .font(.system(size: 15, design: .serif))
                            .foregroundStyle(ShuxiTheme.primary)
                            .lineSpacing(4)
                    }

                    TextField("写下你的想法…", text: $text, axis: .vertical)
                        .font(.system(size: 15))
                        .lineLimit(3...8)
                        .padding(12)
                        .background(ShuxiTheme.surfaceSubtle, in: RoundedRectangle(cornerRadius: 12, style: .continuous))

                    HStack(spacing: 14) {
                        ForEach(BookHighlight.colors, id: \.self) { c in
                            Button {
                                HibiHaptics.selection()
                                color = c
                            } label: {
                                Circle()
                                    .fill(BookHighlightPalette.color(c))
                                    .frame(width: 24, height: 24)
                                    .overlay(
                                        Circle()
                                            .strokeBorder(ShuxiTheme.primary.opacity(color == c ? 0.85 : 0), lineWidth: 2)
                                            .padding(-4)
                                    )
                            }
                            .buttonStyle(.plain)
                        }
                        Spacer()
                    }

                    HStack(spacing: 10) {
                        Button(role: .destructive) {
                            confirmingDelete = true
                        } label: {
                            Text("删除划线")
                                .font(.subheadline.weight(.medium))
                                .foregroundStyle(BookHighlightPalette.color("rose"))
                                .frame(maxWidth: .infinity)
                                .frame(height: 44)
                                .background(BookHighlightPalette.color("rose").opacity(0.12), in: Capsule())
                        }
                        .buttonStyle(.plain)

                        Button {
                            onSave(text, color)
                        } label: {
                            Text("保存")
                                .font(.subheadline.weight(.semibold))
                                .foregroundStyle(ShuxiTheme.primaryButtonFg)
                                .frame(maxWidth: .infinity)
                                .frame(height: 44)
                                .background(ShuxiTheme.primaryButtonBg, in: Capsule())
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(20)
            }
            .background(ShuxiTheme.canvas.ignoresSafeArea())
            .navigationTitle("编辑笔记")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("取消") { dismiss() } }
            }
            .confirmationDialog("删除这条划线和想法？", isPresented: $confirmingDelete, titleVisibility: .visible) {
                Button("删除划线", role: .destructive, action: onDelete)
                Button("取消", role: .cancel) {}
            }
        }
    }
}

struct BookQuoteCardPreviewSheet: View {
    @Environment(\.dismiss) private var dismiss
    let note: BookGlobalNote
    @State private var renderedImage: UIImage?

    private var cardContent: some View {
        VStack(alignment: .leading, spacing: 18) {
            RoundedRectangle(cornerRadius: 1.5)
                .fill(Color(red: 0xB8 / 255, green: 0x7A / 255, blue: 0x24 / 255))
                .frame(width: 28, height: 3)

            Text(note.quote)
                .font(.system(size: 18, weight: .regular, design: .serif))
                .foregroundStyle(Color(red: 0x23 / 255, green: 0x20 / 255, blue: 0x1C / 255))
                .lineSpacing(7)
                .fixedSize(horizontal: false, vertical: true)

            if !note.note.isEmpty {
                Text(note.note)
                    .font(.system(size: 14))
                    .foregroundStyle(Color(red: 0x52 / 255, green: 0x4B / 255, blue: 0x40 / 255))
                    .lineSpacing(4)
                    .padding(.top, 2)
            }

            Rectangle()
                .fill(Color(red: 0x23 / 255, green: 0x20 / 255, blue: 0x1C / 255).opacity(0.10))
                .frame(height: 0.5)

            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("《\(note.bookTitle)》")
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(Color(red: 0x23 / 255, green: 0x20 / 255, blue: 0x1C / 255))
                    let sub = [note.bookAuthors, note.chapterTitle].filter { !$0.isEmpty }.joined(separator: " · ")
                    if !sub.isEmpty {
                        Text(sub)
                            .font(.system(size: 11.5))
                            .foregroundStyle(Color(red: 0x6A / 255, green: 0x62 / 255, blue: 0x56 / 255))
                    }
                }
                Spacer()
                Text("书箱")
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(Color(red: 0x6A / 255, green: 0x62 / 255, blue: 0x56 / 255))
            }
        }
        .padding(28)
        .frame(width: 340, alignment: .leading)
        .background(Color(red: 0xF7 / 255, green: 0xF4 / 255, blue: 0xEE / 255))
        .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 18, style: .continuous).strokeBorder(Color.black.opacity(0.08), lineWidth: 0.5))
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 20) {
                Spacer(minLength: 4)
                cardContent
                    .shadow(color: .black.opacity(0.12), radius: 18, x: 0, y: 8)
                Spacer(minLength: 4)
                if let img = renderedImage {
                    ShareLink(item: Image(uiImage: img), preview: SharePreview("《\(note.bookTitle)》摘录", image: Image(uiImage: img))) {
                        Label("分享或保存金句图", systemImage: "square.and.arrow.up")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(ShuxiTheme.primaryButtonFg)
                            .frame(maxWidth: .infinity)
                            .frame(height: 46)
                            .background(ShuxiTheme.primaryButtonBg, in: Capsule())
                    }
                    .padding(.horizontal, 24)
                }
            }
            .padding(.bottom, 20)
            .navigationTitle("书摘卡片")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("完成") { dismiss() } }
            }
            .onAppear {
                let renderer = ImageRenderer(content: cardContent)
                renderer.scale = 3.0
                renderedImage = renderer.uiImage
            }
        }
    }
}
