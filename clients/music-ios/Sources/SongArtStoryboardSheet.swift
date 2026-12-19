import Nuke
import NukeUI
import SwiftUI

/// 二级故事板 & 四格条漫阅读器：严格零对白气泡，支持分支切换、单幕跳播、原地分叉/重画微输入与二次确认删除。
struct SongArtStoryboardSheet: View {
    let song: Song
    @Bindable var store: YinqiStore
    var isLandscape: Bool = false
    var onJumpToScene: (Int, Int) -> Void // (storyId, sceneNo)

    @Environment(\.dismiss) private var dismiss
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    @State private var selectedStoryID: Int?
    @State private var isComicStrip = false
    @State private var inlineEditor: InlineSceneAction?
    @State private var inlineNote = ""
    @State private var isSubmittingAction = false
    @State private var isRetryingStory = false
    @State private var showDeleteConfirm = false
    @State private var haptic = 0
    @FocusState private var isInlineFocused: Bool

    private enum InlineActionKind: Equatable {
        case redraw
        case branch
    }

    private struct InlineSceneAction: Equatable {
        let storyID: Int
        let sceneNo: Int
        let kind: InlineActionKind
    }

    private var stories: [SongArtStory] {
        store.stories(forLandscape: isLandscape)
    }

    private var currentStory: SongArtStory? {
        if let id = selectedStoryID, let hit = stories.first(where: { $0.id == id }) {
            return hit
        }
        if let active = store.activeStory(forLandscape: isLandscape) {
            return active
        }
        return stories.first
    }

    private var motionAnim: Animation {
        reduceMotion ? .easeOut(duration: 0.14) : .snappy(duration: 0.20, extraBounce: 0)
    }

    var body: some View {
        VStack(spacing: 0) {
            topToolbar
                .padding(.horizontal, 16)
                .padding(.top, 14)
                .padding(.bottom, 10)

            Rectangle()
                .fill(YinqiTheme.hairline)
                .frame(height: 0.5)

            if let story = currentStory {
                storyboardScrollContent(story: story)
            } else {
                emptyStateView
            }
        }
        .presentationDetents([.large])
        .presentationDragIndicator(.visible)
        .onAppear {
            syncInitialStory()
        }
        .onChange(of: stories.map(\.id)) { _, _ in
            if let current = currentStory {
                if selectedStoryID != current.id {
                    selectedStoryID = current.id
                    isComicStrip = (current.narrativeMode == .comic4)
                }
            } else {
                selectedStoryID = nil
            }
        }
        .confirmationDialog(
            "删除这条连续故事？",
            isPresented: $showDeleteConfirm,
            titleVisibility: .visible
        ) {
            if let story = currentStory {
                Button("彻底删除", role: .destructive) {
                    haptic += 1
                    Task {
                        _ = await store.deleteStory(story)
                        if store.stories(forLandscape: isLandscape).isEmpty {
                            dismiss()
                        }
                    }
                }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("会取消未完成的幕次并清理此故事记录")
        }
        .sensoryFeedback(.impact(weight: .light), trigger: haptic)
    }

    // MARK: Single-Row Top Bar

    private var topToolbar: some View {
        HStack(spacing: 10) {
            ScrollView(.horizontal) {
                HStack(spacing: 8) {
                    let isSingleMode = store.activeStory(forLandscape: isLandscape) == nil
                    Button {
                        haptic += 1
                        store.selectActiveStory(nil, forSong: song.id)
                        store.showToast("已切回单张曲绘")
                        dismiss()
                    } label: {
                        Text("单张曲绘")
                            .font(.system(size: 13, weight: isSingleMode ? .semibold : .regular))
                            .foregroundStyle(isSingleMode ? YinqiTheme.primary : YinqiTheme.secondary)
                            .lineLimit(1)
                            .padding(.horizontal, 11)
                            .padding(.vertical, 6)
                            .background(
                                isSingleMode ? YinqiTheme.amber.opacity(0.16) : YinqiTheme.surfaceSubtle,
                                in: .capsule
                            )
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("切回单张曲绘")

                    ForEach(stories) { story in
                        let selected = story.id == currentStory?.id
                        Button {
                            haptic += 1
                            withAnimation(motionAnim) {
                                selectedStoryID = story.id
                                isComicStrip = (story.narrativeMode == .comic4)
                                inlineEditor = nil
                                inlineNote = ""
                            }
                            store.selectActiveStory(story.id, forSong: song.id)
                        } label: {
                            HStack(spacing: 5) {
                                if story.isInFlight {
                                    Circle()
                                        .fill(YinqiTheme.amber)
                                        .frame(width: 5, height: 5)
                                }
                                Text(story.branchLabel)
                                    .font(.system(size: 13, weight: selected ? .semibold : .regular))
                                    .foregroundStyle(selected ? YinqiTheme.primary : YinqiTheme.secondary)
                                    .lineLimit(1)
                            }
                            .padding(.horizontal, 11)
                            .padding(.vertical, 6)
                            .background(
                                selected ? YinqiTheme.amber.opacity(0.16) : YinqiTheme.surfaceSubtle,
                                in: .capsule
                            )
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
            .scrollIndicators(.hidden)

            if currentStory != nil {
                Button {
                    haptic += 1
                    withAnimation(motionAnim) {
                        isComicStrip.toggle()
                        if isComicStrip {
                            inlineEditor = nil
                            isInlineFocused = false
                        }
                    }
                } label: {
                    Text(isComicStrip ? "分镜" : "条漫")
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(YinqiTheme.primary)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .background(YinqiTheme.surfaceSubtle, in: .capsule)
                }
                .buttonStyle(.plain)

                Button {
                    haptic += 1
                    showDeleteConfirm = true
                } label: {
                    Image(systemName: "trash")
                        .font(.system(size: 13.5, weight: .medium))
                        .foregroundStyle(YinqiTheme.secondary)
                        .frame(width: 30, height: 30)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("删除此故事")
            }

            Button {
                dismiss()
            } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(YinqiTheme.secondary)
                    .frame(width: 30, height: 30)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
        }
    }

    // MARK: Storyboard Stream & 4-Panel Comic Strip Mode (Zero Dialogue Bubbles)

    private func storyboardScrollContent(story: SongArtStory) -> some View {
        let scenes = resolvedDisplayScenes(for: story)

        return Group {
            if story.status == .failed && story.scenes.isEmpty {
                VStack(spacing: 14) {
                    Spacer()
                    Image(systemName: "exclamationmark.triangle")
                        .font(.system(size: 26, weight: .regular))
                        .foregroundStyle(Color(red: 214 / 255, green: 72 / 255, blue: 64 / 255))
                    Text(story.error.isEmpty ? "连续故事生成未完成，可重试生成" : story.error)
                        .font(.system(size: 14, weight: .medium))
                        .foregroundStyle(YinqiTheme.primary.opacity(0.88))
                        .multilineTextAlignment(.center)
                        .padding(.horizontal, 28)
                    Button {
                        guard !isRetryingStory else { return }
                        haptic += 1
                        isRetryingStory = true
                        Task {
                            defer { isRetryingStory = false }
                            if let created = await store.retryFailedStory(story) {
                                selectedStoryID = created.id
                                isComicStrip = (created.narrativeMode == .comic4)
                            }
                        }
                    } label: {
                        Text(isRetryingStory ? "重试中…" : "重试生成")
                            .font(.system(size: 13.5, weight: .semibold))
                            .foregroundStyle(Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255))
                            .padding(.horizontal, 18)
                            .padding(.vertical, 8)
                            .background(YinqiTheme.amber, in: .capsule)
                    }
                    .buttonStyle(.plain)
                    .disabled(isRetryingStory)
                    Spacer()
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    if isComicStrip {
                        // 四格条漫模式：6pt 紧凑竖缝纯画面连读，零对白气泡、零隔断文字框
                        LazyVStack(spacing: 6) {
                            ForEach(scenes) { scene in
                                comicStripPanel(scene: scene, story: story)
                            }
                        }
                        .padding(.horizontal, 12)
                        .padding(.vertical, 12)
                    } else {
                        // 竖屏分镜流：无框 12pt 圆角竖图 + 左上第 N 幕微标 + 图下 1 行无框 summary + 右下重画/分叉原地微输入
                        LazyVStack(alignment: .leading, spacing: 20) {
                            ForEach(scenes) { scene in
                                storyboardSceneRow(scene: scene, story: story)
                            }
                        }
                        .padding(.horizontal, 16)
                        .padding(.vertical, 14)
                    }
                }
                .scrollIndicators(.hidden)
                .scrollDismissesKeyboard(.interactively)
                .animation(motionAnim, value: isComicStrip)
                .animation(motionAnim, value: inlineEditor)
            }
        }
    }

    private func storyboardSceneRow(scene: SongArtStoryScene, story: SongArtStory) -> some View {
        let isEditingThis = (inlineEditor?.storyID == story.id && inlineEditor?.sceneNo == scene.sceneNo)
        return VStack(alignment: .leading, spacing: 8) {
            sceneMediaFrame(scene: scene, story: story, compactBadge: false)

            HStack(alignment: .center, spacing: 10) {
                Text(scene.summary.isEmpty ? "第 \(scene.sceneNo) 幕" : scene.summary)
                    .font(.system(size: 13.5, weight: .regular))
                    .foregroundStyle(YinqiTheme.primary.opacity(0.88))
                    .lineLimit(1)

                Spacer(minLength: 8)

                if story.canRedraw(sceneNo: scene.sceneNo) {
                    Button {
                        toggleInlineEditor(storyID: story.id, sceneNo: scene.sceneNo, kind: .redraw)
                    } label: {
                        Text("重画")
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(
                                isEditingThis && inlineEditor?.kind == .redraw
                                    ? YinqiTheme.amber
                                    : YinqiTheme.secondary
                            )
                    }
                    .buttonStyle(.plain)
                }

                if story.canBranch(fromScene: scene.sceneNo) {
                    Button {
                        toggleInlineEditor(storyID: story.id, sceneNo: scene.sceneNo, kind: .branch)
                    } label: {
                        Text("从此幕分叉")
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(
                                isEditingThis && inlineEditor?.kind == .branch
                                    ? YinqiTheme.amber
                                    : YinqiTheme.secondary
                            )
                    }
                    .buttonStyle(.plain)
                }
            }

            if isEditingThis, let editor = inlineEditor {
                inlineActionInputBar(story: story, editor: editor)
                    .transition(.opacity)
            }
        }
    }

    private func comicStripPanel(scene: SongArtStoryScene, story: SongArtStory) -> some View {
        sceneMediaFrame(scene: scene, story: story, compactBadge: true)
    }

    @ViewBuilder
    private func sceneMediaFrame(scene: SongArtStoryScene, story: SongArtStory, compactBadge: Bool) -> some View {
        let aspect: CGFloat = isLandscape ? (3.0 / 2.0) : (2.0 / 3.0)
        let badgeText = compactBadge
            ? String(format: "%02d", scene.sceneNo)
            : String(format: "第 %02d 幕", scene.sceneNo)

        ZStack(alignment: .topLeading) {
            if scene.isReady {
                let fullURL = resolveSongArtMediaURL(scene.url, http: store.library.http)
                let thumbURL = resolveSongArtMediaURL(scene.thumbUrl.isEmpty ? scene.url : scene.thumbUrl, http: store.library.http)

                Color.clear
                    .aspectRatio(aspect, contentMode: .fit)
                    .frame(maxWidth: .infinity)
                    .overlay {
                        ZStack {
                            if let thumbURL, thumbURL != fullURL {
                                LazyImage(url: thumbURL) { state in
                                    if let img = state.image {
                                        img.resizable().scaledToFill()
                                    } else {
                                        YinqiTheme.surfaceSubtle
                                    }
                                }
                                .pipeline(store.library.imagePipeline)
                            } else {
                                YinqiTheme.surfaceSubtle
                            }

                            LazyImage(url: fullURL) { state in
                                if let img = state.image {
                                    img.resizable().scaledToFill()
                                } else {
                                    Color.clear
                                }
                            }
                            .pipeline(store.library.imagePipeline)
                        }
                    }
                    .clipped()
                    .contentShape(Rectangle())
                    .onTapGesture {
                        haptic += 1
                        store.selectActiveStory(story.id, forSong: song.id)
                        onJumpToScene(story.id, scene.sceneNo)
                        dismiss()
                    }
            } else if scene.isFailed {
                VStack(spacing: 10) {
                    Text("第 \(scene.sceneNo) 幕未画成")
                        .font(.system(size: 13.5, weight: .medium))
                        .foregroundStyle(Color(red: 214 / 255, green: 72 / 255, blue: 64 / 255))

                    Button {
                        haptic += 1
                        Task {
                            _ = await store.redrawStoryScene(story, sceneNo: scene.sceneNo, note: "")
                        }
                    } label: {
                        Text("重画此幕")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(YinqiTheme.primary)
                            .padding(.horizontal, 14)
                            .padding(.vertical, 7)
                            .background(YinqiTheme.surfaceElevated, in: .capsule)
                    }
                    .buttonStyle(.plain)
                }
                .frame(maxWidth: .infinity)
                .aspectRatio(aspect, contentMode: .fit)
                .background(Color(red: 214 / 255, green: 72 / 255, blue: 64 / 255).opacity(0.08))
            } else {
                // anchoring / generating / pending gentle placeholder
                VStack(spacing: 8) {
                    ProgressView()
                        .controlSize(.small)
                        .tint(YinqiTheme.amber)
                    Text(pendingStatusLabel(sceneNo: scene.sceneNo, storyStatus: story.status))
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(YinqiTheme.secondary)
                }
                .frame(maxWidth: .infinity)
                .aspectRatio(aspect, contentMode: .fit)
                .background(YinqiTheme.surfaceSubtle)
            }

            // Minimal top-left scene index & timestamp badge (strictly no dialogue bubbles)
            Text(badgeText)
                .font(.system(size: 11, weight: .semibold, design: .monospaced))
                .foregroundStyle(.white.opacity(0.92))
                .padding(.horizontal, 8)
                .padding(.vertical, 4)
                .background(Color.black.opacity(0.46), in: .capsule)
                .padding(10)
        }
        .clipShape(.rect(cornerRadius: 12, style: .continuous))
    }

    // MARK: Inline Single-Line Micro Input (Never Opens a 3rd Nested Sheet!)

    private func inlineActionInputBar(story: SongArtStory, editor: InlineSceneAction) -> some View {
        let placeholder = editor.kind == .branch
            ? "换个走向（可留空）"
            : "说明要微调的画面（可留空）"
        let buttonTitle = editor.kind == .branch ? "分叉" : "重画"

        return HStack(spacing: 10) {
            VStack(spacing: 4) {
                TextField(placeholder, text: $inlineNote)
                    .font(.system(size: 13.5))
                    .foregroundStyle(YinqiTheme.primary)
                    .tint(YinqiTheme.amber)
                    .focused($isInlineFocused)
                    .submitLabel(.go)
                    .onSubmit {
                        submitInlineAction(story: story, editor: editor)
                    }

                Rectangle()
                    .fill(isInlineFocused ? YinqiTheme.amber : YinqiTheme.hairline)
                    .frame(height: isInlineFocused ? 1.0 : 0.5)
            }

            Button {
                submitInlineAction(story: story, editor: editor)
            } label: {
                Text(isSubmittingAction ? "提交中" : buttonTitle)
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255))
                    .padding(.horizontal, 13)
                    .padding(.vertical, 6)
                    .background(YinqiTheme.amber, in: .capsule)
            }
            .buttonStyle(.plain)
            .disabled(isSubmittingAction)

            Button {
                haptic += 1
                withAnimation(motionAnim) {
                    inlineEditor = nil
                    inlineNote = ""
                    isInlineFocused = false
                }
            } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(YinqiTheme.secondary)
                    .padding(4)
            }
            .buttonStyle(.plain)
        }
        .padding(.top, 2)
    }

    private var emptyStateView: some View {
        VStack(spacing: 12) {
            Spacer()
            Image(systemName: "film.stack")
                .font(.system(size: 28, weight: .light))
                .foregroundStyle(YinqiTheme.tertiary)
            Text("当前歌曲暂无连续故事")
                .font(.system(size: 14, weight: .medium))
                .foregroundStyle(YinqiTheme.secondary)
            Spacer()
        }
        .frame(maxWidth: .infinity)
    }

    // MARK: Actions & Helpers

    private func syncInitialStory() {
        let initial = store.activeStory(forLandscape: isLandscape) ?? stories.first
        selectedStoryID = initial?.id
        isComicStrip = (initial?.narrativeMode == .comic4)
    }

    private func toggleInlineEditor(storyID: Int, sceneNo: Int, kind: InlineActionKind) {
        haptic += 1
        let target = InlineSceneAction(storyID: storyID, sceneNo: sceneNo, kind: kind)
        withAnimation(motionAnim) {
            if inlineEditor == target {
                inlineEditor = nil
                inlineNote = ""
                isInlineFocused = false
            } else {
                inlineEditor = target
                inlineNote = ""
                isInlineFocused = true
            }
        }
    }

    private func submitInlineAction(story: SongArtStory, editor: InlineSceneAction) {
        guard !isSubmittingAction else { return }
        haptic += 1
        isSubmittingAction = true
        isInlineFocused = false
        let noteToSend = inlineNote.trimmingCharacters(in: .whitespacesAndNewlines)

        Task {
            defer { isSubmittingAction = false }
            let succeeded: Bool
            switch editor.kind {
            case .redraw:
                succeeded = (await store.redrawStoryScene(story, sceneNo: editor.sceneNo, note: noteToSend)) != nil
            case .branch:
                if let branched = await store.branchStory(story, fromScene: editor.sceneNo, note: noteToSend) {
                    withAnimation(motionAnim) {
                        selectedStoryID = branched.id
                        isComicStrip = (branched.narrativeMode == .comic4)
                    }
                    succeeded = true
                } else {
                    succeeded = false
                }
            }
            if succeeded {
                withAnimation(motionAnim) {
                    inlineEditor = nil
                    inlineNote = ""
                }
            }
        }
    }

    private func resolvedDisplayScenes(for story: SongArtStory) -> [SongArtStoryScene] {
        let ordered = story.sortedScenes
        let expected = max(story.sceneCount, ordered.count)
        guard ordered.count < expected else { return ordered }
        let map = Dictionary(ordered.map { ($0.sceneNo, $0) }, uniquingKeysWith: { first, _ in first })
        let stepMs = story.durationMs > 0 ? (story.durationMs / max(1, expected)) : 40_000
        let placeholderStatus: SongArtSceneStatus = story.status == .failed ? .failed : .pending
        return (1...expected).map { no in
            if let existing = map[no] { return existing }
            return SongArtStoryScene(
                id: -(story.id * 100 + no),
                sceneNo: no,
                summary: "",
                startMs: (no - 1) * stepMs,
                endMs: no * stepMs,
                status: placeholderStatus
            )
        }
    }

    private func pendingStatusLabel(sceneNo: Int, storyStatus: SongArtStoryStatus) -> String {
        if storyStatus == .planning { return "构思分镜中" }
        if storyStatus == .anchoring && sceneNo == 1 { return "第 1 幕锚定中" }
        return "第 \(sceneNo) 幕绘制中"
    }
}
