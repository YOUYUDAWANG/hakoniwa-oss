import SwiftUI

/// Multi-scene narrative timeline micro-track docked 10pt above `playerDock`.
/// - Controls visible: 28pt frameless segmented progress rail (4 or 6 segments) with tap-to-seek,
///   failed-segment inline redraw, and compact right-edge `分叉` / `重画` actions expanding an in-place 44pt input bar.
/// - Controls hidden: collapses to a 22% hairline tucked near the bottom edge without obstructing artwork.
/// - Strictly zero dialogue bubbles (user iron law #2) and zero heavy fog/cards (iron law #4).
struct SongArtStoryTrackView: View {
    let story: SongArtStory
    let activeScene: SongArtStoryScene?
    let controlsVisible: Bool
    let isBrightBackdrop: Bool
    @Bindable var store: YinqiStore
    let onJumpToScene: (SongArtStoryScene) -> Void
    var onExitStory: (() -> Void)? = nil
    var onInteraction: () -> Void = {}
    var onInputActiveChanged: ((Bool) -> Void)? = nil

    enum InlineActionMode: Equatable {
        case branch(sceneNo: Int)
        case redraw(sceneNo: Int)

        var sceneNo: Int {
            switch self {
            case .branch(let n), .redraw(let n): n
            }
        }

        var badgeText: String {
            switch self {
            case .branch(let n): "第\(n)幕分叉"
            case .redraw(let n): "重画第\(n)幕"
            }
        }

        var placeholder: String {
            switch self {
            case .branch: "换个走向（可留空）"
            case .redraw: "怎么重画这一幕（可留空）"
            }
        }
    }

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var inlineAction: InlineActionMode? = nil
    @State private var inputText = ""
    @State private var isSubmitting = false
    @State private var isRetryingStory = false
    @FocusState private var isInputFocused: Bool

    private var isEmptyFailedStory: Bool {
        story.status == .failed && story.scenes.isEmpty
    }

    private var orderedScenes: [SongArtStoryScene] {
        let sorted = story.sortedScenes
        if !sorted.isEmpty { return sorted }
        let count = max(1, story.sceneCount)
        let placeholderStatus: SongArtSceneStatus = story.status == .failed ? .failed : .pending
        return (1...count).map { idx in
            SongArtStoryScene(id: -idx, sceneNo: idx, status: placeholderStatus)
        }
    }

    private var trackInk: Color {
        isBrightBackdrop
            ? Color(red: 28 / 255, green: 27 / 255, blue: 25 / 255)
            : Color(red: 1.0, green: 0.992, blue: 0.973)
    }

    private var accentColor: Color {
        isBrightBackdrop
            ? Color(red: 158 / 255, green: 84 / 255, blue: 6 / 255)
            : YinqiTheme.amberOnDark
    }

    private var brightActionPillFill: Color {
        isBrightBackdrop
            ? Color(red: 252 / 255, green: 249 / 255, blue: 244 / 255).opacity(0.80)
            : Color.black.opacity(0.28)
    }

    private var failedColor: Color {
        Color(red: 0.90, green: 0.34, blue: 0.30)
    }

    private func openInlineAction(_ mode: InlineActionMode) {
        onInteraction()
        withAnimation(reduceMotion ? nil : .snappy(duration: 0.20, extraBounce: 0)) {
            if inlineAction == mode {
                inlineAction = nil
                isInputFocused = false
            } else {
                inlineAction = mode
                inputText = ""
                isInputFocused = true
            }
        }
    }

    private func closeInlineAction() {
        isInputFocused = false
        withAnimation(reduceMotion ? nil : .snappy(duration: 0.18, extraBounce: 0)) {
            inlineAction = nil
            inputText = ""
        }
    }

    private func submitInlineAction() {
        guard let mode = inlineAction, !isSubmitting else { return }
        let note = inputText.trimmingCharacters(in: .whitespacesAndNewlines)
        isSubmitting = true
        onInteraction()
        Task {
            defer { isSubmitting = false }
            let result: SongArtStory?
            switch mode {
            case .branch(let sceneNo):
                result = await store.branchStory(story, fromScene: sceneNo, note: note)
            case .redraw(let sceneNo):
                result = await store.redrawStoryScene(story, sceneNo: sceneNo, note: note)
            }
            if result != nil {
                closeInlineAction()
            }
        }
    }

    var body: some View {
        VStack(spacing: 8) {
            if controlsVisible, let action = inlineAction {
                inlineMicroInputBar(for: action)
                    .transition(.opacity)
            }

            if controlsVisible {
                activeTrackBar
            } else {
                hairlineTrackBar
            }
        }
        .padding(.horizontal, 22)
        .onChange(of: inlineAction) { _, next in
            onInputActiveChanged?(next != nil)
        }
        .onChange(of: controlsVisible) { _, visible in
            if !visible && inlineAction != nil {
                closeInlineAction()
            }
        }
        .onChange(of: story.id) { _, _ in
            closeInlineAction()
        }
    }

    // MARK: - Controls-Visible 28pt Frameless Track

    private var activeTrackBar: some View {
        HStack(spacing: 10) {
            HStack(spacing: 4) {
                ForEach(orderedScenes) { scene in
                    segmentView(for: scene, interactive: true)
                }
            }
            .frame(maxWidth: .infinity)

            HStack(spacing: 6) {
                if isEmptyFailedStory {
                    Button {
                        guard !isRetryingStory else { return }
                        isRetryingStory = true
                        onInteraction()
                        Task {
                            defer { isRetryingStory = false }
                            _ = await store.retryFailedStory(story)
                        }
                    } label: {
                        Text(isRetryingStory ? "重试中" : "重试")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(accentColor)
                            .padding(.horizontal, 9)
                            .frame(height: 24)
                            .background(brightActionPillFill, in: .capsule)
                            .frame(minHeight: 36)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .disabled(isRetryingStory)
                    .accessibilityLabel("重试生成故事")
                } else if let sc = activeScene {
                    let canBranch = story.canBranch(fromScene: sc.sceneNo)
                    let canRedraw = story.canRedraw(sceneNo: sc.sceneNo)
                    if canBranch {
                        let isActive = inlineAction == .branch(sceneNo: sc.sceneNo)
                        Button {
                            openInlineAction(.branch(sceneNo: sc.sceneNo))
                        } label: {
                            Text("分叉")
                                .font(.system(size: 12, weight: isActive ? .semibold : .semibold))
                                .foregroundStyle(isActive ? accentColor : trackInk.opacity(0.94))
                                .padding(.horizontal, 9)
                                .frame(height: 24)
                                .background(brightActionPillFill, in: .capsule)
                                .frame(minHeight: 36)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("从此幕分叉")
                    }

                    if canRedraw {
                        let isActive = inlineAction == .redraw(sceneNo: sc.sceneNo)
                        Button {
                            openInlineAction(.redraw(sceneNo: sc.sceneNo))
                        } label: {
                            Text("重画")
                                .font(.system(size: 12, weight: isActive ? .semibold : .semibold))
                                .foregroundStyle(isActive ? accentColor : trackInk.opacity(0.94))
                                .padding(.horizontal, 9)
                                .frame(height: 24)
                                .background(brightActionPillFill, in: .capsule)
                                .frame(minHeight: 36)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("重画此幕")
                    }
                }

                if let onExitStory {
                    Button {
                        closeInlineAction()
                        onExitStory()
                    } label: {
                        HStack(spacing: 3) {
                            Image(systemName: "xmark")
                                .font(.system(size: 9.5, weight: .bold))
                            Text("退出")
                                .font(.system(size: 12, weight: .semibold))
                        }
                        .foregroundStyle(trackInk.opacity(0.96))
                        .padding(.horizontal, 9)
                        .frame(height: 24)
                        .background(
                            (isBrightBackdrop
                                ? Color(red: 252 / 255, green: 249 / 255, blue: 244 / 255).opacity(0.84)
                                : Color.black.opacity(0.36)),
                            in: .capsule
                        )
                        .overlay {
                            Capsule().strokeBorder(
                                isBrightBackdrop ? Color.black.opacity(0.10) : Color.white.opacity(0.16),
                                lineWidth: 0.5
                            )
                        }
                        .frame(minHeight: 36)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("退出剧情模式")
                }
            }
        }
        .frame(height: 28)
    }

    // MARK: - Controls-Faded 22% Hairline Track

    private var hairlineTrackBar: some View {
        HStack(spacing: 4) {
            ForEach(orderedScenes) { scene in
                segmentView(for: scene, interactive: false)
            }
        }
        .frame(height: 6)
        .opacity(0.22)
        .allowsHitTesting(false)
    }

    // MARK: - Segment Rendering

    @ViewBuilder
    private func segmentView(for scene: SongArtStoryScene, interactive: Bool) -> some View {
        let isCurrent = activeScene?.id == scene.id
        let barHeight: CGFloat = interactive ? 2.5 : 2.0

        let bar = ZStack(alignment: .leading) {
            if scene.isPending {
                if !reduceMotion && interactive {
                    PhaseAnimator([false, true]) { pulse in
                        Capsule()
                            .fill(trackInk.opacity(pulse ? 0.40 : 0.16))
                            .frame(height: barHeight)
                    } animation: { _ in
                        .easeInOut(duration: 1.1)
                    }
                } else {
                    Capsule()
                        .fill(trackInk.opacity(0.24))
                        .frame(height: barHeight)
                }
            } else if scene.isFailed {
                HStack(spacing: 3) {
                    Capsule()
                        .fill(failedColor.opacity(0.65))
                        .frame(height: barHeight)
                    Circle()
                        .fill(failedColor)
                        .frame(width: interactive ? 4.5 : 3.5, height: interactive ? 4.5 : 3.5)
                }
            } else {
                Capsule()
                    .fill(isCurrent ? accentColor : trackInk.opacity(0.45))
                    .frame(height: barHeight)
            }
        }
        .frame(maxWidth: .infinity)
        .frame(height: interactive ? 28 : 6)

        if interactive {
            Button {
                onInteraction()
                if scene.isReady {
                    onJumpToScene(scene)
                } else if scene.isFailed && story.canRedraw(sceneNo: scene.sceneNo) {
                    openInlineAction(.redraw(sceneNo: scene.sceneNo))
                }
            } label: {
                bar.contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(scene.isPending)
            .accessibilityLabel("第 \(scene.sceneNo) 幕\(scene.isFailed ? "，未画成，点按重画" : "")")
        } else {
            bar
        }
    }

    // MARK: - In-Place 44pt Single-Line Micro Input Bar

    private func inlineMicroInputBar(for action: InlineActionMode) -> some View {
        let barInk: Color = isBrightBackdrop ? YinqiTheme.ink : .white
        let barAccent: Color = isBrightBackdrop ? YinqiTheme.amber : YinqiTheme.amberOnDark
        return HStack(spacing: 8) {
            Text(action.badgeText)
                .font(.system(size: 11.5, weight: .semibold).monospacedDigit())
                .foregroundStyle(barAccent)
                .lineLimit(1)

            TextField(action.placeholder, text: $inputText)
                .font(.system(size: 13.5))
                .foregroundStyle(barInk)
                .tint(barAccent)
                .focused($isInputFocused)
                .submitLabel(.send)
                .onSubmit(submitInlineAction)

            Button {
                submitInlineAction()
            } label: {
                if isSubmitting {
                    ProgressView()
                        .controlSize(.mini)
                        .tint(.black)
                        .frame(width: 44, height: 28)
                } else {
                    Text("开始")
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(isBrightBackdrop ? .white : .black)
                        .padding(.horizontal, 12)
                        .frame(height: 28)
                }
            }
            .background(barAccent, in: .capsule)
            .buttonStyle(.plain)
            .disabled(isSubmitting)

            Button {
                closeInlineAction()
            } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(barInk.opacity(0.80))
                    .frame(width: 44, height: 44)
                    .contentShape(Circle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel("收起输入框")
        }
        .padding(.leading, 14)
        .padding(.trailing, 4)
        .frame(height: 44)
        .glassEffect(.regular, in: .capsule)
    }
}
