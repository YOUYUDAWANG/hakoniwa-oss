import SwiftUI

struct NowPlayingArtOverlayView<HeaderGesture: Gesture>: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let topBarGlassNamespace: Namespace.ID
    let isLandscape: Bool
    let arts: [SongArtImage]
    let otherArtsCount: Int
    let activeArt: SongArtImage?
    let ambientArt: SongArtImage?
    let stories: [SongArtStory]
    let activeStory: SongArtStory?
    let activeStoryScene: SongArtStoryScene?
    let style: ArtLyricStyle
    let safeTop: CGFloat
    let safeBottom: CGFloat
    let dismissHeight: CGFloat
    let headerDismissEnabled: Bool
    let headerDismissGesture: HeaderGesture

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let coverID = store.songArtCoverID(forLandscape: isLandscape)
        let showChrome = !ui.isAdjustingArtFrame && ui.artControlsVisible && !ui.isLongPressPureView
            && !ui.showsSongArtCreator && ui.repairingArt == nil
        let hasVisualArt = activeArt != nil || ambientArt != nil || activeStoryScene != nil
        let dynamicCaption = style.usesMotionLayout && hasVisualArt && !isLandscape
        // 稳住曲绘歌词基准位：控制层淡出时不让歌词从 260pt 暴跳回 28pt，仅保留微幅呼吸感（<= 16pt）。
        let lyricBottomClearance: CGFloat = {
            var base: CGFloat = 172
            if activeStory != nil { base += 34 }
            if !showChrome {
                return base - 12
            }
            if activeArt == nil && ambientArt != nil && activeStory == nil { base += 36 }
            if store.player.failure != nil { base += 36 }
            return base + 4
        }()

        let effectiveLayout: SongArtPresentationLayout = (!isLandscape && !ui.isAdjustingArtFrame)
            ? store.preferredArtPresentationLayout
            : .cinema

        ZStack {
            if effectiveLayout == .cinema {
                NowPlayingArtLyricStageView(
                    store: store,
                    ui: ui,
                    style: style,
                    dynamicCaption: dynamicCaption,
                    bottomClearance: lyricBottomClearance,
                    dismissHeight: dismissHeight
                )

                if !showChrome && !ui.isLongPressPureView && !ui.isAdjustingArtFrame
                    && !ui.showsSongArtCreator && ui.repairingArt == nil && hasVisualArt,
                   let song = store.player.current {
                    SongArtEditorialColophonView(
                        song: song,
                        activeArt: activeArt ?? ambientArt,
                        activeStory: activeStory,
                        profile: ui.activeArtProfile,
                        lyricStyle: style,
                        safeTop: safeTop
                    )
                    .transition(.opacity)
                }
            }

            if !hasVisualArt && showChrome {
                NowPlayingEmptyArtStatusView(
                    store: store,
                    ui: ui,
                    isLandscape: isLandscape,
                    otherArtsCount: otherArtsCount,
                    safeTop: safeTop
                )
            }

            if ui.isAdjustingArtFrame, let art = activeArt {
                NowPlayingArtFramingControlsView(
                    store: store,
                    ui: ui,
                    art: art,
                    safeBottom: safeBottom
                )
                .transition(.opacity)
            }

            if activeArt == nil, ambientArt != nil, activeStory == nil, showChrome {
                VStack(spacing: 0) {
                    Spacer(minLength: 0)
                    Button {
                        ui.openCreatorOverlay(reduceMotion: reduceMotion)
                    } label: {
                        HStack(spacing: 6) {
                            Image(systemName: "sparkles")
                                .font(.system(size: 11.5, weight: .semibold))
                                .foregroundStyle(YinqiTheme.amberOnDark)
                            Text("同专辑氛围 · 画这首")
                                .font(.system(size: 12.5, weight: .medium))
                                .foregroundStyle(.white.opacity(0.92))
                        }
                        .padding(.horizontal, 14)
                        .padding(.vertical, 7)
                        .glassEffect(.regular.interactive(), in: .capsule)
                    }
                    .buttonStyle(.plain)
                    .padding(.bottom, max(safeBottom, 12) + 86)
                }
                .transition(.opacity)
                .zIndex(12)
            }

            if !ui.isAdjustingArtFrame && !ui.showsSongArtCreator && ui.repairingArt == nil {
                NowPlayingArtChromeLayerView(
                    store: store,
                    ui: ui,
                    topBarGlassNamespace: topBarGlassNamespace,
                    isLandscape: isLandscape,
                    arts: arts,
                    activeArt: activeArt,
                    coverID: coverID,
                    stories: stories,
                    activeStory: activeStory,
                    activeStoryScene: activeStoryScene,
                    style: style,
                    showChrome: showChrome,
                    safeBottom: safeBottom,
                    dismissHeight: dismissHeight,
                    headerDismissEnabled: headerDismissEnabled,
                    headerDismissGesture: headerDismissGesture
                )
            }

            if let target = ui.repairingArt {
                NowPlayingArtRepairLayerView(
                    store: store,
                    ui: ui,
                    target: target,
                    safeBottom: safeBottom
                )
                .transition(.opacity)
                .zIndex(25)
            }

            if ui.showsSongArtCreator, let song = store.player.current {
                SongArtFloatingCreatorOverlay(
                    song: song,
                    store: store,
                    isLandscape: isLandscape,
                    isBrightBackdrop: ui.activeArtProfile.isBrightBackdrop,
                    initialStyleKey: ui.creatorInitialStyleKey,
                    onExpandedChange: { expanded in
                        withAnimation(reduceMotion ? nil : .easeOut(duration: 0.16)) {
                            ui.isCreatorExpanded = expanded
                        }
                    },
                    onDismiss: {
                        ui.closeCreatorOverlay(reduceMotion: reduceMotion)
                    }
                )
                .transition(.opacity)
                .zIndex(30)
            }
        }
        .coordinateSpace(name: "songArtControls")
        .animation(reduceMotion ? nil : .snappy(duration: 0.20, extraBounce: 0), value: ui.isAdjustingArtFrame)
        .animation(reduceMotion ? nil : .snappy(duration: 0.22, extraBounce: 0), value: ui.showsSongArtCreator)
        .animation(reduceMotion ? nil : .snappy(duration: 0.20, extraBounce: 0), value: ui.repairingArt?.id)
        .animation(reduceMotion ? nil : .snappy(duration: 0.20, extraBounce: 0), value: ui.showsQuickArtActions)
    }
}

private struct NowPlayingArtLyricStageView: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let style: ArtLyricStyle
    let dynamicCaption: Bool
    let bottomClearance: CGFloat
    let dismissHeight: CGFloat

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let lyricOpacity: Double = {
            if style == .pureArt || ui.isAdjustingArtFrame || ui.isLongPressPureView || ui.showsSongArtCreator || ui.isCreatorExpanded || ui.repairingArt != nil {
                return 0
            }
            return 1.0
        }()
        let lyric = ArtLyricOverlay(
            store: store,
            style: style,
            profile: ui.activeArtProfile,
            columnHeight: dismissHeight * 0.56,
            dynamicCaption: dynamicCaption,
            onSingleTapCanvas: { ui.toggleArtControlsVisibility(reduceMotion: reduceMotion) },
            onDoubleTapLyrics: { ui.openLyricsFromArt(store: store) }
        )
        .id(store.currentLyricsSongID)

        Group {
            if dynamicCaption {
                lyric
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottomLeading)
                    .padding(.horizontal, 24)
                    .padding(.top, 56)
                    .padding(.bottom, bottomClearance)
            } else if style == .vertical {
                lyric
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: ui.activeArtProfile.preferredEdge == .trailing ? .topTrailing : .topLeading)
                    .padding(.horizontal, 24)
                    .padding(.top, 58)
                    .padding(.bottom, bottomClearance)
            } else if style.usesMotionLayout && !dynamicCaption {
                VStack(spacing: 0) {
                    Spacer(minLength: 0)
                    lyric
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 24)
                        .padding(.bottom, bottomClearance)
                }
            }
        }
        .opacity(lyricOpacity)
        .allowsHitTesting(lyricOpacity > 0.5 && !ui.showsQuickArtActions)
        .animation(
            (reduceMotion || ui.showsSongArtCreator || ui.repairingArt != nil) ? nil : .easeOut(duration: 0.16),
            value: lyricOpacity
        )
        .animation(reduceMotion ? nil : .easeOut(duration: 0.18), value: bottomClearance)
    }
}

private struct NowPlayingArtFramingControlsView: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let art: SongArtImage
    let safeBottom: CGFloat

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let warmAmber = YinqiTheme.amberOnDark
        VStack(spacing: 0) {
            Spacer(minLength: 0)
            VStack(spacing: 12) {
                HStack(spacing: 6) {
                    Text("双指缩放 · 单指拖动取景")
                        .font(.caption.weight(.medium))
                        .foregroundStyle(.white.opacity(0.90))
                    Text(String(format: "%.1f×", ui.draftArtCropTransform.scale))
                        .font(.caption.weight(.semibold).monospacedDigit())
                        .foregroundStyle(warmAmber)
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 6)
                .glassEffect(.regular, in: .capsule)

                GlassEffectContainer(spacing: 10) {
                    HStack(spacing: 10) {
                        Button {
                            ui.hapticTrigger += 1
                            withAnimation(reduceMotion ? nil : .snappy(duration: 0.20, extraBounce: 0)) {
                                ui.draftArtCropTransform = store.artCropTransform(for: art.imageId)
                                ui.isAdjustingArtFrame = false
                            }
                            ui.wakeArtControls(reduceMotion: reduceMotion)
                        } label: {
                            Text("取消")
                                .font(.subheadline.weight(.medium))
                                .foregroundStyle(.white.opacity(0.88))
                                .padding(.horizontal, 16)
                                .padding(.vertical, 10)
                        }
                        .buttonStyle(.plain)
                        .glassEffect(.regular.interactive(), in: .capsule)

                        Button {
                            ui.hapticTrigger += 1
                            withAnimation(reduceMotion ? nil : .snappy(duration: 0.22, extraBounce: 0)) {
                                ui.draftArtCropTransform = .identity
                            }
                            ui.framingPreviewToken += 1
                        } label: {
                            Label("重置", systemImage: "arrow.counterclockwise")
                                .font(.subheadline.weight(.medium))
                                .foregroundStyle(.white.opacity(ui.draftArtCropTransform.isIdentity ? 0.45 : 0.94))
                                .padding(.horizontal, 16)
                                .padding(.vertical, 10)
                        }
                        .buttonStyle(.plain)
                        .glassEffect(.regular.interactive(), in: .capsule)
                        .disabled(ui.draftArtCropTransform.isIdentity)

                        Button {
                            ui.hapticTrigger += 1
                            let natSize = CGSize(
                                width: CGFloat(max(1, art.width ?? Int(ui.currentCanvasSize.width))),
                                height: CGFloat(max(1, art.height ?? Int(ui.currentCanvasSize.height)))
                            )
                            let clamped = ui.draftArtCropTransform.clamped(imageSize: natSize, canvasSize: ui.currentCanvasSize)
                            ui.draftArtCropTransform = clamped
                            store.setArtCropTransform(clamped, for: art.imageId)
                            ui.activeArtProfileKey = ""
                            ui.activeArtProfilePixelArea = 0
                            withAnimation(reduceMotion ? nil : .snappy(duration: 0.20, extraBounce: 0)) {
                                ui.isAdjustingArtFrame = false
                            }
                            ui.framingPreviewToken += 1
                            ui.wakeArtControls(reduceMotion: reduceMotion)
                            store.showToast(clamped.isIdentity ? "已恢复默认构图" : "已保存这张曲绘的构图")
                        } label: {
                            Label("完成", systemImage: "checkmark")
                                .font(.subheadline.weight(.semibold))
                                .foregroundStyle(.black)
                                .padding(.horizontal, 22)
                                .padding(.vertical, 10)
                                .background(warmAmber, in: .capsule)
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
            .padding(.bottom, max(16, safeBottom > 0 ? 12 : 22))
        }
    }
}

private struct NowPlayingArtChromeLayerView<HeaderGesture: Gesture>: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let topBarGlassNamespace: Namespace.ID
    let isLandscape: Bool
    let arts: [SongArtImage]
    let activeArt: SongArtImage?
    let coverID: Int?
    let stories: [SongArtStory]
    let activeStory: SongArtStory?
    let activeStoryScene: SongArtStoryScene?
    let style: ArtLyricStyle
    let showChrome: Bool
    let safeBottom: CGFloat
    let dismissHeight: CGFloat
    let headerDismissEnabled: Bool
    let headerDismissGesture: HeaderGesture

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let activeIdx = activeArt.flatMap { cur in arts.firstIndex(where: { $0.imageId == cur.imageId }) } ?? 0
        let effectiveLayout: SongArtPresentationLayout = (!isLandscape && !ui.isAdjustingArtFrame)
            ? store.preferredArtPresentationLayout
            : .cinema
        let isBrightBottom = (effectiveLayout == .cinema) && ui.activeArtProfile.isBrightBackdrop
        let stageInk: Color = isBrightBottom
            ? Color(red: 28 / 255, green: 27 / 255, blue: 25 / 255)
            : .white
        let warmAmber = isBrightBottom
            ? Color(red: 156 / 255, green: 82 / 255, blue: 4 / 255)
            : YinqiTheme.amberOnDark
        let brightControlFill: Color = isBrightBottom
            ? Color(red: 252 / 255, green: 249 / 255, blue: 244 / 255).opacity(0.76)
            : .clear

        ZStack {
            VStack(spacing: 0) {
                Spacer(minLength: 0)

                if showChrome && store.player.failure != nil {
                    Button {
                        ui.hapticTrigger += 1
                        ui.wakeArtControls(reduceMotion: reduceMotion)
                        store.player.play()
                    } label: {
                        Label("播放失败，点此重试", systemImage: "arrow.clockwise")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 14)
                            .padding(.vertical, 7)
                            .background(YinqiTheme.amberOnDark.opacity(0.90), in: .capsule)
                    }
                    .buttonStyle(.plain)
                    .padding(.bottom, 10)
                }

                if let story = activeStory, showChrome {
                    SongArtStoryTrackView(
                        story: story,
                        activeScene: activeStoryScene,
                        controlsVisible: true,
                        isBrightBackdrop: isBrightBottom,
                        store: store,
                        onJumpToScene: { scene in ui.pinStoryScene(scene, store: store) },
                        onExitStory: {
                            ui.exitStoryMode(forSong: story.songId, store: store, reduceMotion: reduceMotion)
                        },
                        onInteraction: { ui.noteArtInteraction() },
                        onInputActiveChanged: { ui.isStoryInputActive = $0 }
                    )
                    .padding(.bottom, 6)
                    .transition(.opacity)
                }

                // 轻底元信息行：把歌名·歌手、画风/幕次和拇指可达的喜欢/标畸形收拢在一行，彻底解放上半屏画面
                if showChrome, let song = store.player.current {
                    HStack(spacing: 10) {
                        Button {
                            if activeStory != nil {
                                ui.hapticTrigger += 1
                                ui.showsStoryboard = true
                            } else if arts.count > 1 {
                                ui.hapticTrigger += 1
                                ui.noteArtInteraction()
                                let nextIdx = (activeIdx + 1) % arts.count
                                withAnimation(reduceMotion ? nil : .easeOut(duration: 0.16)) {
                                    ui.selectedArtID = arts[nextIdx].imageId
                                }
                            }
                        } label: {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(song.title)
                                    .font(.system(size: 16, weight: .bold))
                                    .tracking(-0.25)
                                    .foregroundStyle(stageInk)
                                    .lineLimit(1)
                                HStack(spacing: 5) {
                                    let cleanAlbum = song.album.trimmingCharacters(in: .whitespacesAndNewlines)
                                    let artistAlbum: String = {
                                        let base = song.artist.isEmpty ? "未知歌手" : song.artist
                                        if !cleanAlbum.isEmpty && cleanAlbum != song.title {
                                            return "\(base) · \(cleanAlbum)"
                                        }
                                        return base
                                    }()
                                    Text(artistAlbum)
                                        .lineLimit(1)
                                    if let story = activeStory {
                                        let sceneNum = activeStoryScene?.sceneNo ?? max(1, story.readyCount)
                                        let totalScenes = max(story.sceneCount, story.scenes.count, 1)
                                        Text("· 故事 \(sceneNum)/\(totalScenes)")
                                            .fontWeight(.semibold)
                                            .foregroundStyle(warmAmber)
                                    } else if let art = activeArt {
                                        let parts = [art.formLabel, art.styleLabel]
                                            .compactMap { $0?.trimmingCharacters(in: .whitespacesAndNewlines) }
                                            .filter { !$0.isEmpty }
                                        let label = parts.isEmpty ? "曲绘" : parts.joined(separator: " · ")
                                        let suffix = arts.count > 1 ? "· \(label) \(activeIdx + 1)/\(arts.count)" : "· \(label)"
                                        Text(suffix)
                                            .lineLimit(1)
                                    }
                                }
                                .font(.caption.weight(.medium).monospacedDigit())
                                .foregroundStyle(stageInk.opacity(isBrightBottom ? 0.88 : 0.72))
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .shadow(
                            color: isBrightBottom
                                ? Color(red: 252 / 255, green: 249 / 255, blue: 244 / 255).opacity(0.95)
                                : .black.opacity(0.45),
                            radius: isBrightBottom ? 3 : 5,
                            y: isBrightBottom ? 0 : 1
                        )
                        .shadow(
                            color: isBrightBottom
                                ? Color(red: 252 / 255, green: 249 / 255, blue: 244 / 255).opacity(0.78)
                                : .clear,
                            radius: 8,
                            y: 0
                        )

                        if !isLandscape {
                            Button {
                                ui.hapticTrigger += 1
                                ui.noteArtInteraction()
                                let next = store.preferredArtPresentationLayout.next
                                withAnimation(reduceMotion ? nil : .snappy(duration: 0.20, extraBounce: 0)) {
                                    store.preferredArtPresentationLayout = next
                                }
                                store.showToast("曲绘界面：\(next.label)")
                            } label: {
                                Image(systemName: store.preferredArtPresentationLayout.icon)
                                    .font(.system(size: 13.5, weight: .semibold))
                                    .foregroundStyle(stageInk.opacity(0.92))
                                    .frame(width: 34, height: 34)
                                    .background(brightControlFill, in: .circle)
                                    .glassEffect(.regular.interactive(), in: .circle)
                                    .frame(width: 40, height: 44)
                                    .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("切换曲绘界面：当前\(store.preferredArtPresentationLayout.label)")
                        }

                        let starred = store.isStarred(song)
                        Button {
                            ui.hapticTrigger += 1
                            ui.noteArtInteraction()
                            store.toggleFavorite(song)
                        } label: {
                            Image(systemName: starred ? "heart.fill" : "heart")
                                .font(.system(size: 15, weight: .semibold))
                                .foregroundStyle(starred ? warmAmber : stageInk.opacity(0.92))
                                .frame(width: 34, height: 34)
                                .background(brightControlFill, in: .circle)
                                .glassEffect(.regular.interactive(), in: .circle)
                                .frame(width: 44, height: 44)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel(starred ? "取消喜欢" : "喜欢")
                    }
                    .padding(.horizontal, 20)
                    .padding(.bottom, 6)
                    .transition(.opacity)
                }

                NowPlayingDockView(
                    store: store,
                    ui: ui,
                    safeBottom: safeBottom,
                    badge: nil,
                    ink: stageInk,
                    darkInk: isBrightBottom,
                    onInteraction: { ui.noteArtInteraction() }
                ) {
                    // 一键在「动态歌词 ↔ 竖排歌词 ↔ 隐藏歌词」间轮切，零二级弹窗！
                    Button {
                        ui.cycleArtLyricStyle(store: store, reduceMotion: reduceMotion)
                        if let song = store.player.current { store.ensureLyricsLoaded(for: song) }
                    } label: {
                        Text(store.preferredArtLyricStyle.shortLabel)
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(stageInk.opacity(0.94))
                            .padding(.horizontal, 11)
                            .frame(height: 30)
                            .background(brightControlFill, in: .capsule)
                            .glassEffect(.regular.interactive(), in: .capsule)
                            .frame(minHeight: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("切换曲绘歌词：当前\(store.preferredArtLyricStyle.label)")
                }
                .background(Color.black.opacity(0.001))
                .opacity(showChrome ? 1 : 0)
                .allowsHitTesting(showChrome)
                .animation(reduceMotion ? nil : .easeOut(duration: showChrome ? 0.12 : 0.22), value: showChrome)
            }

            if let story = activeStory, !showChrome, !ui.isLongPressPureView {
                VStack(spacing: 0) {
                    Spacer(minLength: 0)
                    SongArtStoryTrackView(
                        story: story,
                        activeScene: activeStoryScene,
                        controlsVisible: false,
                        isBrightBackdrop: isBrightBottom,
                        store: store,
                        onJumpToScene: { scene in ui.pinStoryScene(scene, store: store) }
                    )
                    .padding(.bottom, 6)
                }
                .allowsHitTesting(false)
                .transition(.opacity)
            }
        }
    }
}

private struct NowPlayingArtRepairLayerView: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let target: SongArtRepairTarget
    let safeBottom: CGFloat

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(spacing: 0) {
            Spacer(minLength: 0)
            SongArtInlineRepairBar(
                target: target,
                store: store,
                onFollowStyle: { styleKey in
                    ui.repairingArt = nil
                    ui.openCreatorOverlay(initialStyleKey: styleKey, reduceMotion: reduceMotion)
                },
                onDismiss: {
                    withAnimation(reduceMotion ? nil : .snappy(duration: 0.20, extraBounce: 0)) {
                        ui.repairingArt = nil
                    }
                    ui.noteArtInteraction()
                }
            )
            .padding(.bottom, max(8, safeBottom > 0 ? 4 : 12))
        }
    }
}

private struct NowPlayingEmptyArtStatusView: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let isLandscape: Bool
    let otherArtsCount: Int
    let safeTop: CGFloat

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let orientWord = isLandscape ? "横屏" : "竖屏"
        VStack(spacing: 12) {
            if store.isLoadingSongArt {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small).tint(.white.opacity(0.85))
                    Text("正在载入\(orientWord)曲绘…")
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(.white.opacity(0.78))
                }
            } else if store.currentSongArtActiveJobs > 0 {
                VStack(spacing: 8) {
                    ProgressView().controlSize(.regular).tint(YinqiTheme.amberOnDark)
                    Text("正在绘制\(orientWord)曲绘")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.white.opacity(0.90))
                }
            } else if !store.player.network.isOnline {
                Text("离线中")
                    .font(.subheadline)
                    .foregroundStyle(.white.opacity(0.62))
            } else {
                VStack(spacing: 12) {
                    if store.currentSongArtRecentError?.isEmpty == false {
                        Text("上次没画成")
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(YinqiTheme.amberOnDark.opacity(0.95))
                    } else {
                        Text("这首歌还没有\(orientWord)曲绘")
                            .font(.subheadline.weight(.medium))
                            .foregroundStyle(.white.opacity(0.72))
                    }
                    Button {
                        ui.openCreatorOverlay(reduceMotion: reduceMotion)
                    } label: {
                        Label(
                            store.currentSongArtRecentError == nil ? "画一张" : "重画",
                            systemImage: "sparkles"
                        )
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.black)
                        .padding(.horizontal, 18)
                        .padding(.vertical, 10)
                        .background(YinqiTheme.amberOnDark, in: .capsule)
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .multilineTextAlignment(.center)
        .padding(.horizontal, 32)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: isLandscape ? .top : .center)
        .padding(.top, isLandscape ? max(safeTop + 58, 70) : 0)
    }
}

struct NowPlayingArtMoreMenu: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let topBarGlassNamespace: Namespace.ID
    let song: Song
    let activeArt: SongArtImage?
    let coverID: Int?
    let stories: [SongArtStory]
    let activeStory: SongArtStory?
    var ink: Color = .white
    var scrim: Color = .clear

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.openURL) private var openURL

    var body: some View {
        Menu {
            if let story = activeStory {
                Section {
                    Button {
                        ui.exitStoryMode(forSong: story.songId, store: store, reduceMotion: reduceMotion)
                    } label: {
                        Label("退出剧情模式", systemImage: "xmark.circle")
                    }

                    Button {
                        ui.hapticTrigger += 1
                        ui.showsStoryboard = true
                    } label: {
                        Label("查看故事板", systemImage: "rectangle.grid.1x2")
                    }
                }
            } else if !stories.isEmpty {
                Section {
                    Button {
                        ui.hapticTrigger += 1
                        ui.showsStoryboard = true
                    } label: {
                        Label("查看连续故事", systemImage: "film.stack")
                    }
                }
            }

            Section {
                Menu {
                    ForEach(SongArtPresentationLayout.allCases) { layout in
                        Button {
                            ui.hapticTrigger += 1
                            withAnimation(reduceMotion ? nil : .snappy(duration: 0.20, extraBounce: 0)) {
                                store.preferredArtPresentationLayout = layout
                            }
                        } label: {
                            Label(
                                layout.label,
                                systemImage: store.preferredArtPresentationLayout == layout ? "checkmark" : layout.icon
                            )
                        }
                    }
                } label: {
                    Label("曲绘界面 · \(store.preferredArtPresentationLayout.shortLabel)", systemImage: store.preferredArtPresentationLayout.icon)
                }

                if let art = activeArt, activeStory == nil {
                    let isPinned = coverID == art.imageId
                    Button {
                        store.pinSongArtWithOrientation(songID: song.id, imageID: art.imageId, isPortrait: art.isPortrait, song: song)
                    } label: {
                        Label(
                            isPinned ? "已是主曲绘" : "设为主曲绘",
                            systemImage: isPinned ? "pin.fill" : "pin"
                        )
                    }

                    Button {
                        ui.creationParamsArt = art
                    } label: {
                        Label("创作参数", systemImage: "info.circle")
                    }

                    Button {
                        ui.saveArtImageToPhotos(art, store: store)
                    } label: {
                        Label("存到相册", systemImage: "square.and.arrow.down")
                    }
                }
            } header: {
                if activeStory == nil {
                    let meta = [activeArt?.formLabel, activeArt?.styleLabel]
                        .compactMap { $0?.trimmingCharacters(in: .whitespacesAndNewlines) }
                        .filter { !$0.isEmpty }
                        .joined(separator: " · ")
                    if !meta.isEmpty {
                        Text(meta)
                    }
                }
            }

            Section {
                Toggle("显示译文", isOn: $store.showLyricTranslation)

                Button {
                    ui.showsLyricCandidates = true
                } label: {
                    Label("更换歌词", systemImage: "magnifyingglass")
                }

                Menu {
                    let moment = store.momentKind(for: song)
                    SongMenuItems(
                        song: song,
                        store: store,
                        context: SongMenuContext(
                            isCurrentPlaying: true,
                            hideFavoriteButton: true,
                            isPinnedOffline: store.cache.isPinned(song.id),
                            isAlreadyIngested: store.ingestedSongIDs.contains(song.id),
                            showAvoid: true
                        ),
                        fromPlayer: true
                    )
                    if let mv = store.currentMV, let url = mv.watchURL {
                        Button {
                            openURL(url)
                        } label: {
                            Label("观看 MV", systemImage: "play.tv")
                        }
                    }
                    Divider()
                    Button {
                        ui.hapticTrigger += 1
                        store.setSongMoment(song, kind: moment == .more ? .off : .more)
                    } label: {
                        Label(moment == .more ? "取消还想继续听" : "还想继续听", systemImage: moment == .more ? "checkmark" : "sparkles")
                    }
                    Button {
                        ui.hapticTrigger += 1
                        store.setSongMoment(song, kind: moment == .cool ? .off : .cool)
                    } label: {
                        Label(moment == .cool ? "取消暂时听腻" : "暂时听腻了", systemImage: moment == .cool ? "checkmark" : "pause.circle")
                    }
                    Menu("睡眠定时") {
                        ForEach([15, 30, 45, 60], id: \.self) { mins in
                            Button("\(mins) 分钟") {
                                store.player.setSleepTimer(minutes: mins)
                                store.showToast("将于 \(mins) 分钟后停止播放")
                            }
                        }
                        Button("本曲结束后停止") {
                            store.player.setSleepAfterCurrentTrack()
                            store.showToast("本曲结束后停止播放")
                        }
                        if store.player.sleepUntil != nil || store.player.sleepAfterCurrentTrack {
                            Divider()
                            Button("关闭定时", role: .destructive) { store.player.clearSleepTimer() }
                        }
                    }
                } label: {
                    Label("这首歌与定时", systemImage: "music.note")
                }
            }

            // 将重度 AI 创作、修补、构图、评价、故事板与清理动作统一收纳至二级「曲绘工坊」，
            // 保持主播放「更多」菜单轻量克制，同时不删减任何功能。
            Section {
                Menu {
                    Button {
                        ui.hapticTrigger += 1
                        ui.openCreatorOverlay(reduceMotion: reduceMotion)
                    } label: {
                        Label("新建 / 创作设置", systemImage: "sparkles")
                    }

                    if let art = activeArt, activeStory == nil {
                        Divider()

                        Button {
                            ui.hapticTrigger += 1
                            ui.draftArtCropTransform = store.artCropTransform(for: art.imageId)
                            withAnimation(reduceMotion ? nil : .snappy(duration: 0.20, extraBounce: 0)) {
                                ui.isAdjustingArtFrame = true
                            }
                        } label: {
                            Label("调整曲绘构图", systemImage: "crop")
                        }

                        Button {
                            ui.hapticTrigger += 1
                            ui.noteArtInteraction()
                            ui.repairingArt = SongArtRepairTarget(
                                imageId: art.imageId,
                                songId: song.id,
                                title: song.title,
                                styleLabel: art.styleLabel,
                                imagePath: art.thumbUrl ?? art.url,
                                isPortrait: art.isPortrait,
                                styleKey: art.styleKey
                            )
                        } label: {
                            Label("局部无痕修补", systemImage: "wand.and.stars")
                        }

                        Button {
                            ui.openDefectSheet(
                                imageID: art.imageId,
                                rating: art.rating ?? 0,
                                defects: art.defectTags,
                                tasteTags: art.tasteTags,
                                isStory: false
                            )
                        } label: {
                            Label("评价与整理曲绘", systemImage: art.defectTags.isEmpty ? "tag" : "flag")
                        }

                        Button {
                            ui.hapticTrigger += 1
                            Task {
                                _ = await store.extendArtIntoStory(song: song, art: art, isLandscape: !art.isPortrait)
                            }
                        } label: {
                            Label("顺着这帧拍故事", systemImage: "sparkles.rectangle.stack")
                        }

                        Divider()

                        Button {
                            ui.hapticTrigger += 1
                            let arts = ui.orientationArts(store: store, isLandscape: ui.isCurrentLandscape)
                            let nextID = ui.adjacentArtID(afterRemoving: art.imageId, in: arts)
                            Task {
                                let ok = await store.archiveSongArtImage(imageID: art.imageId, archived: true, songID: song.id)
                                guard ok, store.player.current?.id == song.id else { return }
                                let remaining = ui.orientationArts(store: store, isLandscape: ui.isCurrentLandscape)
                                if let nextID, remaining.contains(where: { $0.imageId == nextID }) {
                                    ui.selectedArtID = nextID
                                } else {
                                    ui.selectedArtID = remaining.first?.imageId
                                }
                            }
                        } label: {
                            Label("归档隐藏", systemImage: "archivebox")
                        }

                        Button(role: .destructive) {
                            ui.pendingDeleteArt = art
                        } label: {
                            Label("删除这张曲绘", systemImage: "trash")
                        }
                    } else if let story = activeStory {
                        Divider()

                        Button {
                            guard let scene = store.pickStoryFrame(
                                in: story,
                                atTimeMs: 0,
                                manualPinSceneNo: ui.manualPinSceneNo
                            ), let sceneImgID = scene.imageId else { return }
                            let existingScene = store.songArtGallery.first(where: { $0.imageId == sceneImgID })
                            ui.openDefectSheet(
                                imageID: sceneImgID,
                                rating: existingScene?.rating ?? 0,
                                defects: existingScene?.defectTags ?? [],
                                tasteTags: existingScene?.tasteTags ?? [],
                                isStory: true
                            )
                        } label: {
                            Label("评价当前一幕", systemImage: "tag")
                        }
                    }

                    if !stories.isEmpty {
                        Button {
                            ui.hapticTrigger += 1
                            ui.showsStoryboard = true
                        } label: {
                            Label("查看故事板", systemImage: "rectangle.grid.1x2")
                        }
                    }
                } label: {
                    Label("曲绘工坊", systemImage: "paintpalette")
                }
            }
        } label: {
            Image(systemName: "ellipsis")
                .font(.system(size: 16, weight: .semibold))
                .foregroundStyle(ink)
                .frame(width: 36, height: 36)
                .background(scrim, in: .circle)
                .glassEffect(.regular.interactive(), in: .circle)
                .frame(width: 40, height: 44)
                .contentShape(Rectangle())
        }
        .glassEffectID("art-more-btn", in: topBarGlassNamespace)
        .accessibilityLabel("更多操作")
    }
}
