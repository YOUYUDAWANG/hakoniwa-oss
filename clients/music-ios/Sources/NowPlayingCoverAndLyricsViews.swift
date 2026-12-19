import AVKit
import SwiftUI

/// 统一顶部三态导航栏（封面 · 歌词 · 曲绘），在三种模式中保持完全一致的位置与物理心智。
struct NowPlayingUnifiedTopBar: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let topBarGlassNamespace: Namespace.ID
    let activeArt: SongArtImage?
    let activeStory: SongArtStory?
    let stories: [SongArtStory]
    let coverID: Int?
    let inFlightCount: Int
    let onDismiss: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    private var mode: PlayerDisplayMode { store.preferredPlayerMode }
    private var isBrightTop: Bool {
        mode == .art && store.preferredArtPresentationLayout == .cinema && ui.activeArtProfile.isBrightTopBackdrop
    }
    private var topInk: Color { isBrightTop ? Color(red: 28 / 255, green: 27 / 255, blue: 25 / 255) : .white }
    private var topArtScrim: Color {
        guard mode == .art else { return .clear }
        return isBrightTop
            ? Color(red: 252 / 255, green: 249 / 255, blue: 244 / 255).opacity(0.68)
            : Color(red: 18 / 255, green: 16 / 255, blue: 14 / 255).opacity(0.46)
    }

    var body: some View {
        GlassEffectContainer(spacing: 8) {
            ZStack {
                // 绝对水平居中的统一三态胶囊：无论右侧按钮数如何变化，1 像素都不跳动
                HStack(spacing: 2) {
                    modeSegment(.cover, title: "封面")
                    modeSegment(.lyrics, title: "歌词")
                    modeSegment(.art, title: "曲绘")
                }
                .padding(3)
                .background(topArtScrim, in: .capsule)
                .glassEffect(.regular, in: .capsule)
                .glassEffectID("np-mode-switcher", in: topBarGlassNamespace)

                HStack(spacing: 8) {
                    Button {
                        ui.hapticTrigger += 1
                        onDismiss()
                    } label: {
                        Image(systemName: "chevron.down")
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(topInk)
                            .frame(width: 36, height: 36)
                            .background(topArtScrim, in: .circle)
                            .glassEffect(.regular.interactive(), in: .circle)
                            .frame(width: 44, height: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .glassEffectID("np-dismiss", in: topBarGlassNamespace)
                    .accessibilityLabel("收起播放器")

                    Spacer(minLength: 0)

                    trailingControls
                }
            }
        }
        .padding(.horizontal, 12)
        .padding(.top, 2)
        .padding(.bottom, 2)
    }

    private func modeSegment(_ target: PlayerDisplayMode, title: String) -> some View {
        let selected = mode == target
        return Button {
            guard mode != target else { return }
            ui.hapticTrigger += 1
            ui.setMode(target, store: store)
            if target == .lyrics, let song = store.player.current {
                store.ensureLyricsLoaded(for: song)
            } else if target == .art, let song = store.player.current {
                store.ensureSongArtLoaded(for: song)
            }
        } label: {
            Text(title)
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(
                    selected
                        ? (isBrightTop ? .white : Color(red: 28 / 255, green: 27 / 255, blue: 25 / 255))
                        : topInk.opacity(mode == .art ? 0.94 : 0.76)
                )
                .padding(.horizontal, 12)
                .frame(height: 30)
                .background(
                    selected ? (isBrightTop ? Color(red: 28 / 255, green: 27 / 255, blue: 25 / 255).opacity(0.90) : Color.white.opacity(0.94)) : Color.clear,
                    in: .capsule
                )
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    @ViewBuilder
    private var trailingControls: some View {
        if mode == .art, let song = store.player.current {
            HStack(spacing: 4) {
                Button {
                    ui.openCreatorOverlay(reduceMotion: reduceMotion)
                } label: {
                    ZStack(alignment: .topTrailing) {
                        Image(systemName: "sparkles")
                            .font(.system(size: 14.5, weight: .semibold))
                            .foregroundStyle(isBrightTop ? Color(red: 185 / 255, green: 112 / 255, blue: 12 / 255) : YinqiTheme.amberOnDark)
                            .frame(width: 36, height: 36)
                        if inFlightCount > 0 {
                            Circle()
                                .fill(YinqiTheme.amberOnDark)
                                .frame(width: 7, height: 7)
                                .offset(x: -5, y: 6)
                        }
                    }
                    .background(topArtScrim, in: .circle)
                    .glassEffect(.regular.interactive(), in: .circle)
                    .frame(width: 40, height: 44)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .glassEffectID("np-art-creator", in: topBarGlassNamespace)
                .accessibilityLabel("曲绘创作")

                NowPlayingArtMoreMenu(
                    store: store,
                    ui: ui,
                    topBarGlassNamespace: topBarGlassNamespace,
                    song: song,
                    activeArt: activeArt,
                    coverID: coverID,
                    stories: stories,
                    activeStory: activeStory,
                    ink: topInk,
                    scrim: topArtScrim
                )
            }
        } else if mode == .lyrics, let song = store.player.current {
            NowPlayingLyricsOptionsMenu(song: song, store: store, ui: ui)
        } else if let song = store.player.current {
            NowPlayingPlayerMoreMenu(song: song, store: store, ui: ui)
        } else {
            Color.clear.frame(width: 44, height: 44)
        }
    }
}

struct NowPlayingCoverModeView: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let coverSide: CGFloat

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var player: MusicPlayer { store.player }
    private var song: Song? { player.current }

    var body: some View {
        VStack(spacing: 0) {
            Spacer(minLength: 10)

            NowPlayingCoverArtCard(
                store: store,
                ui: ui,
                coverSide: coverSide,
                reduceMotion: reduceMotion
            )

            Spacer(minLength: 20)

            NowPlayingCoverMetadataRow(store: store, ui: ui)

            LiveLyricTeaserRow(
                store: store,
                statusLine: ui.criticalStatusLine(store: store) == nil ? ui.statusLine(store: store) : ""
            ) {
                ui.hapticTrigger += 1
                if player.failure != nil {
                    player.play()
                } else {
                    ui.setMode(.lyrics, store: store)
                    if let song { store.ensureLyricsLoaded(for: song) }
                }
            }
            .padding(.horizontal, 28)
            .padding(.top, 14)

            Spacer(minLength: 10)
        }
    }
}

private struct NowPlayingCoverArtCard: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let coverSide: CGFloat
    let reduceMotion: Bool

    @State private var swipeOffsetX: CGFloat = 0
    @State private var swipeCommitted = false
    @State private var swipeHapticTrigger = 0

    private var player: MusicPlayer { store.player }
    private var song: Song? { player.current }

    var body: some View {
        Group {
            if let uiImage = player.artwork {
                Image(uiImage: uiImage)
                    .resizable()
                    .scaledToFill()
            } else {
                CoverView(
                    coverID: song?.resolvedCoverID,
                    pipeline: store.library.imagePipeline,
                    http: store.library.http,
                    size: coverSide,
                    cornerRadius: 12,
                    requestPixelSize: 640
                )
            }
        }
        .frame(width: coverSide, height: coverSide)
        .clipShape(.rect(cornerRadius: 12, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(.white.opacity(0.14), lineWidth: 0.5)
        )
        .shadow(color: .black.opacity(0.38), radius: 28, x: 0, y: 16)
        .offset(x: swipeOffsetX)
        .opacity(1.0 - min(0.28, abs(Double(swipeOffsetX)) / 260.0))
        .scaleEffect(player.wantsPlayback || player.isBuffering ? 1.0 : 0.84)
        .animation(reduceMotion ? nil : .spring(duration: 0.42, bounce: 0.06), value: player.wantsPlayback)
        .highPriorityGesture(
            DragGesture(minimumDistance: 16)
                .onChanged { value in
                    let dx = value.translation.width
                    let dy = value.translation.height
                    guard abs(dx) > abs(dy) * 1.25 else { return }
                    let canPrev = player.queue.previous != nil || player.canRestartCurrentTrack || player.repeatMode == .all
                    let canNext = player.queue.next != nil || player.repeatMode == .all
                    let allowed = (dx < 0 && canNext) || (dx > 0 && canPrev)
                    let resistance: CGFloat = allowed ? 0.55 : 0.16
                    swipeOffsetX = max(-96, min(96, dx * resistance))
                    if allowed && abs(dx) >= 68 && !swipeCommitted {
                        swipeCommitted = true
                        swipeHapticTrigger &+= 1
                    } else if abs(dx) < 56 {
                        swipeCommitted = false
                    }
                }
                .onEnded { value in
                    let dx = value.translation.width
                    let predicted = value.predictedEndTranslation.width
                    let canPrev = player.queue.previous != nil || player.canRestartCurrentTrack || player.repeatMode == .all
                    let canNext = player.queue.next != nil || player.repeatMode == .all
                    let triggeredNext = canNext && (dx <= -68 || predicted <= -120)
                    let triggeredPrev = canPrev && (dx >= 68 || predicted >= 120)
                    swipeCommitted = false
                    withAnimation(reduceMotion ? nil : .snappy(duration: 0.22, extraBounce: 0)) {
                        swipeOffsetX = 0
                    }
                    if triggeredNext {
                        swipeHapticTrigger &+= 1
                        player.next()
                    } else if triggeredPrev {
                        swipeHapticTrigger &+= 1
                        player.previous()
                    }
                }
        )
        .sensoryFeedback(.impact(weight: .medium), trigger: swipeHapticTrigger)
    }
}

private struct NowPlayingCoverMetadataRow: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState

    private var song: Song? { store.player.current }

    var body: some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 3) {
                if let song {
                    Text(song.title)
                        .font(.system(size: 21, weight: .bold))
                        .tracking(-0.35)
                        .foregroundStyle(.white)
                        .lineLimit(1)
                } else {
                    Text("尚未播放")
                        .font(.system(size: 21, weight: .bold))
                        .tracking(-0.35)
                        .lineLimit(1)
                }
                if let song {
                    Button {
                        if let arid = song.artistId, !arid.isEmpty {
                            store.handleSongMenuAction(.goToArtist(arid), song: song, fromPlayer: true)
                        } else {
                            store.openArtistByName(song.artist, fromPlayer: true)
                        }
                    } label: {
                        HStack(spacing: 3) {
                            Text(song.artist.isEmpty ? "未知歌手" : song.artist)
                                .font(.system(size: 16.5, weight: .regular))
                                .foregroundStyle(.white.opacity(0.72))
                                .lineLimit(1)
                            Image(systemName: "chevron.right")
                                .font(.system(size: 11, weight: .semibold))
                                .foregroundStyle(.white.opacity(0.42))
                        }
                    }
                    .buttonStyle(.plain)
                    if let critical = ui.criticalStatusLine(store: store) {
                        Text(critical)
                            .font(.caption2.weight(.medium).monospacedDigit())
                            .foregroundStyle(YinqiTheme.amberOnDark.opacity(0.88))
                            .lineLimit(1)
                    } else if let whisper = store.songMemory(for: song.id)?.whisper,
                              !whisper.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        Button {
                            ui.hapticTrigger += 1
                            store.infoSong = song
                        } label: {
                            HStack(spacing: 4) {
                                Image(systemName: "sparkle")
                                    .font(.system(size: 9.5, weight: .semibold))
                                    .foregroundStyle(YinqiTheme.amberOnDark.opacity(0.85))
                                Text(whisper)
                                    .font(.caption.weight(.regular))
                                    .foregroundStyle(.white.opacity(0.64))
                                    .lineLimit(1)
                            }
                        }
                        .buttonStyle(.plain)
                        .padding(.top, 2)
                        .accessibilityLabel("时光微光：\(whisper)")
                    }
                } else {
                    Text("从曲库中选一首歌")
                        .font(.subheadline)
                        .foregroundStyle(.white.opacity(0.62))
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)

            if let song {
                let starred = store.isStarred(song)
                Button {
                    ui.hapticTrigger += 1
                    store.toggleFavorite(song)
                } label: {
                    Image(systemName: starred ? "heart.fill" : "heart")
                        .font(.system(size: 16, weight: .medium))
                        .foregroundStyle(starred ? YinqiTheme.amberOnDark : .white)
                        .frame(width: 36, height: 36)
                        .background(.white.opacity(0.12), in: .circle)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(starred ? "取消喜欢" : "喜欢")
            }
        }
        .padding(.horizontal, 28)
    }
}

struct NowPlayingLyricsModeView<HeaderGesture: Gesture>: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let headerDismissGesture: HeaderGesture

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(spacing: 0) {
            if let song = store.player.current {
                HStack(spacing: 8) {
                    Text(song.artist.isEmpty ? song.title : "\(song.title) · \(song.artist)")
                        .font(.footnote.weight(.medium))
                        .foregroundStyle(.white.opacity(0.64))
                        .lineLimit(1)
                    Spacer(minLength: 0)
                }
                .padding(.horizontal, 24)
                .padding(.top, 2)
                .padding(.bottom, 6)
                .background(Color.black.opacity(0.001))
                .highPriorityGesture(headerDismissGesture)
            }

            LyricsScrollView(
                store: store,
                onOpenCandidates: { ui.showsLyricCandidates = true },
                onBrowsingChanged: { browsing in
                    withAnimation(reduceMotion ? nil : .smooth(duration: 0.28)) {
                        ui.isBrowsingLyrics = browsing
                    }
                }
            )

            if ui.isTuningLyricOffset {
                NowPlayingLyricOffsetBar(store: store, ui: ui)
                    .padding(.horizontal, 20)
                    .padding(.bottom, 8)
                    .transition(.opacity.combined(with: .move(edge: .bottom)))
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.16), value: ui.isTuningLyricOffset)
    }
}

private struct NowPlayingLyricOffsetBar: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState

    @State private var dragStartOffset: Double?
    @State private var lastTickStep: Int = 0

    private var formattedOffset: String {
        let v = store.lyricOffsetSeconds
        let roundedTenths = (v * 10).rounded() / 10
        if abs(v - roundedTenths) < 0.01 {
            return String(format: "%+.1fs", v)
        }
        return String(format: "%+.2fs", v)
    }

    var body: some View {
        VStack(spacing: 8) {
            HStack(spacing: 8) {
                Button {
                    ui.hapticTrigger += 1
                    store.adjustLyricOffset(deltaSeconds: -0.1)
                } label: {
                    Text("-0.1")
                        .font(.caption.weight(.semibold).monospacedDigit())
                        .foregroundStyle(.white.opacity(0.90))
                        .padding(.horizontal, 9)
                        .padding(.vertical, 5)
                        .background(.white.opacity(0.12), in: .capsule)
                }
                .buttonStyle(.plain)

                Text(formattedOffset)
                    .font(.caption.weight(.bold).monospacedDigit())
                    .foregroundStyle(YinqiTheme.amberOnDark)
                    .frame(minWidth: 48)

                Button {
                    ui.hapticTrigger += 1
                    store.adjustLyricOffset(deltaSeconds: 0.1)
                } label: {
                    Text("+0.1")
                        .font(.caption.weight(.semibold).monospacedDigit())
                        .foregroundStyle(.white.opacity(0.90))
                        .padding(.horizontal, 9)
                        .padding(.vertical, 5)
                        .background(.white.opacity(0.12), in: .capsule)
                }
                .buttonStyle(.plain)

                Spacer(minLength: 4)

                if abs(store.lyricOffsetSeconds) > 0.01 {
                    Button("重置") {
                        ui.hapticTrigger += 1
                        store.resetLyricOffset()
                    }
                    .font(.caption.weight(.medium))
                    .foregroundStyle(.white.opacity(0.75))
                    .buttonStyle(.plain)
                }

                Button("完成") {
                    ui.hapticTrigger += 1
                    ui.isTuningLyricOffset = false
                }
                .font(.caption.weight(.semibold))
                .foregroundStyle(.black)
                .padding(.horizontal, 11)
                .padding(.vertical, 5)
                .background(YinqiTheme.amberOnDark, in: .capsule)
                .buttonStyle(.plain)
            }

            // Camera-style fine tactile offset ruler: 10pt drag = 0.05s step with crisp selection haptics.
            GeometryReader { geo in
                let width = max(1, geo.size.width)
                let centerX = width * 0.5
                let stepPx: CGFloat = 10.0
                let currentSteps = store.lyricOffsetSeconds / 0.05

                ZStack {
                    Canvas { ctx, size in
                        let halfTicks = Int(ceil(size.width / (2 * stepPx))) + 2
                        let baseStep = Int(floor(currentSteps))
                        let frac = currentSteps - Double(baseStep)
                        for delta in (-halfTicks)...halfTicks {
                            let stepIdx = baseStep + delta
                            let x = centerX + CGFloat(Double(delta) - frac) * stepPx
                            guard x >= 4 && x <= size.width - 4 else { continue }
                            let isMajor = stepIdx % 10 == 0 // 0.5s
                            let isMid = stepIdx % 2 == 0    // 0.1s
                            let h: CGFloat = isMajor ? 14 : (isMid ? 9 : 5)
                            let alpha: Double = isMajor ? 0.80 : (isMid ? 0.44 : 0.22)
                            let edgeFade = min(1.0, min(x, size.width - x) / 28.0)
                            let rect = CGRect(x: x - 0.75, y: (size.height - h) * 0.5, width: 1.5, height: h)
                            ctx.fill(Path(roundedRect: rect, cornerRadius: 0.75), with: .color(.white.opacity(alpha * Double(edgeFade))))
                        }
                    }

                    Capsule()
                        .fill(YinqiTheme.amberOnDark)
                        .frame(width: 2.2, height: 18)
                }
                .contentShape(Rectangle())
                .gesture(
                    DragGesture(minimumDistance: 2)
                        .onChanged { value in
                            if dragStartOffset == nil {
                                dragStartOffset = store.lyricOffsetSeconds
                                lastTickStep = Int((store.lyricOffsetSeconds / 0.05).rounded())
                            }
                            guard let base = dragStartOffset, let songID = store.currentLyricsSongID else { return }
                            let stepDelta = Int((-value.translation.width / stepPx).rounded())
                            let target = min(30.0, max(-30.0, round((base + Double(stepDelta) * 0.05) * 20) / 20))
                            let quantizedStep = Int((target / 0.05).rounded())
                            if quantizedStep != lastTickStep {
                                lastTickStep = quantizedStep
                                store.setLyricOffset(seconds: target, for: songID)
                            }
                        }
                        .onEnded { _ in
                            dragStartOffset = nil
                        }
                )
            }
            .frame(height: 22)
            .sensoryFeedback(.selection, trigger: lastTickStep)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .glassEffect(.regular, in: .rect(cornerRadius: 20, style: .continuous))
    }
}

struct NowPlayingLandscapeSplitView: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let size: CGSize
    let hasOrientationArt: Bool
    let onDismiss: () -> Void

    var body: some View {
        HStack(spacing: 12) {
            NowPlayingLandscapeControlPane(
                store: store,
                ui: ui,
                coverSide: max(100, min(size.height * 0.33, size.width * 0.22, 152)),
                hasOrientationArt: hasOrientationArt,
                onDismiss: onDismiss
            )
            .padding(.horizontal, 14)
            .padding(.vertical, 6)
            .frame(width: min(size.width * 0.44, 380))

            NowPlayingLandscapeLyricsPane(store: store, ui: ui)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .padding(.trailing, 12)
        }
    }
}

private struct NowPlayingLandscapeControlPane: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let coverSide: CGFloat
    let hasOrientationArt: Bool
    let onDismiss: () -> Void

    private var player: MusicPlayer { store.player }
    private var song: Song? { player.current }

    var body: some View {
        VStack(spacing: 8) {
            HStack(spacing: 8) {
                Button(action: onDismiss) {
                    Image(systemName: "chevron.down")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(.white.opacity(0.9))
                        .frame(width: 36, height: 36)
                        .glassEffect(.regular.interactive(), in: .circle)
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("收起播放器")
                Spacer()
                if let song {
                    let starred = store.isStarred(song)
                    Button {
                        ui.hapticTrigger += 1
                        store.toggleFavorite(song)
                    } label: {
                        Image(systemName: starred ? "heart.fill" : "heart")
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(starred ? YinqiTheme.amberOnDark : .white)
                            .frame(width: 36, height: 36)
                            .glassEffect(.regular.interactive(), in: .circle)
                            .frame(width: 44, height: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    NowPlayingLyricsOptionsMenu(song: song, store: store, ui: ui)
                    NowPlayingPlayerMoreMenu(song: song, store: store, ui: ui)
                }
            }

            Spacer(minLength: 2)

            Group {
                if let uiImage = player.artwork {
                    Image(uiImage: uiImage).resizable().scaledToFill()
                } else {
                    CoverView(
                        coverID: song?.resolvedCoverID,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        size: coverSide,
                        cornerRadius: 12,
                        requestPixelSize: 480
                    )
                }
            }
            .frame(width: coverSide, height: coverSide)
            .clipShape(.rect(cornerRadius: 12, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(.white.opacity(0.14), lineWidth: 0.5))
            .shadow(color: .black.opacity(0.35), radius: 14, y: 8)

            VStack(spacing: 1) {
                Text(song?.title ?? "尚未播放")
                    .font(.subheadline.weight(.bold))
                    .lineLimit(1)
                Text(song?.artist ?? "")
                    .font(.caption)
                    .foregroundStyle(.white.opacity(0.70))
                    .lineLimit(1)
            }

            ScrubProgressBar(player: player, centerBadge: ui.qualityBadge(store: store), onScrubStateChanged: { ui.isScrubbingProgress = $0 })

            HStack(spacing: 22) {
                Button { ui.hapticTrigger += 1; player.previous() } label: {
                    Image(systemName: "backward.fill")
                        .font(.system(size: 20))
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                Button { ui.hapticTrigger += 1; player.toggle() } label: {
                    Image(systemName: player.wantsPlayback ? "pause.fill" : "play.fill")
                        .font(.system(size: 26))
                        .frame(width: 48, height: 48)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                Button { ui.hapticTrigger += 1; player.next() } label: {
                    Image(systemName: "forward.fill")
                        .font(.system(size: 20))
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }

            HStack(spacing: 18) {
                Button {
                    ui.hapticTrigger += 1
                    ui.setMode(.art, store: store)
                    if let song { store.ensureSongArtLoaded(for: song) }
                } label: {
                    Label("曲绘", systemImage: hasOrientationArt ? "photo.artframe" : "sparkles.rectangle.stack")
                        .font(.caption.weight(.semibold))
                        .padding(.horizontal, 10)
                        .frame(height: 30)
                        .glassEffect(.regular.interactive(), in: .capsule)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("横屏曲绘")
                AirPlayPicker().frame(width: 36, height: 36)
                Button { ui.hapticTrigger += 1; ui.showsQueue = true } label: {
                    Image(systemName: "list.bullet")
                        .font(.system(size: 16))
                        .frame(width: 44, height: 44)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
            .foregroundStyle(.white.opacity(0.86))

            Spacer(minLength: 2)
        }
    }
}

private struct NowPlayingLandscapeLyricsPane: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState

    var body: some View {
        VStack(spacing: 0) {
            LyricsScrollView(store: store, onOpenCandidates: { ui.showsLyricCandidates = true })
            if ui.isTuningLyricOffset {
                NowPlayingLyricOffsetBar(store: store, ui: ui)
                    .padding(.horizontal, 12)
                    .padding(.bottom, 8)
            }
        }
    }
}

struct NowPlayingDockView<Leading: View>: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let safeBottom: CGFloat
    let badge: String?
    var ink: Color = .white
    var darkInk: Bool = false
    var showsPlaybackModes: Bool = false
    var onInteraction: () -> Void = {}
    @ViewBuilder let leading: () -> Leading

    private var player: MusicPlayer { store.player }

    private var repeatAccessibilityValue: String {
        switch player.repeatMode {
        case .off: "关闭"
        case .all: "列表循环"
        case .one: "单曲循环"
        }
    }

    var body: some View {
        VStack(spacing: showsPlaybackModes ? 12 : 8) {
            ScrubProgressBar(
                player: player,
                centerBadge: badge,
                compact: true,
                ink: ink,
                darkInk: darkInk,
                sectionStarts: store.currentAudioIntel?.songID == player.current?.id ? (store.currentAudioIntel?.sectionStarts ?? []) : [],
                onInteraction: onInteraction,
                onScrubStateChanged: { ui.isScrubbingProgress = $0 }
            )
            .padding(.horizontal, 22)

            if showsPlaybackModes {
                // 封面播放页：5 键直达（随机 · 上一首 · 播放/暂停 · 下一首 · 单曲/列表循环）+ 底部极简投放与队列
                HStack(spacing: 0) {
                    Button {
                        ui.hapticTrigger += 1
                        onInteraction()
                        player.toggleShuffle()
                    } label: {
                        Image(systemName: "shuffle")
                            .font(.system(size: 16, weight: player.shuffleEnabled ? .bold : .medium))
                            .foregroundStyle(player.shuffleEnabled ? ink : ink.opacity(0.46))
                            .frame(width: 36, height: 36)
                            .background(player.shuffleEnabled ? ink.opacity(0.16) : .clear, in: .circle)
                            .frame(width: 44, height: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("随机播放")
                    .accessibilityValue(player.shuffleEnabled ? "开启" : "关闭")

                    Spacer()

                    previousButton

                    Spacer()

                    playPauseButton

                    Spacer()

                    nextButton

                    Spacer()

                    Button {
                        ui.hapticTrigger += 1
                        onInteraction()
                        player.cycleRepeatMode()
                    } label: {
                        Image(systemName: player.repeatMode.icon)
                            .font(.system(size: 16, weight: player.repeatMode != .off ? .bold : .medium))
                            .foregroundStyle(player.repeatMode != .off ? ink : ink.opacity(0.46))
                            .frame(width: 36, height: 36)
                            .background(player.repeatMode != .off ? ink.opacity(0.16) : .clear, in: .circle)
                            .frame(width: 44, height: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("循环模式")
                    .accessibilityValue(repeatAccessibilityValue)
                }
                .padding(.horizontal, 20)

                HStack(spacing: 0) {
                    leading()
                        .frame(width: 48, height: 36, alignment: .leading)
                    Spacer()
                    queueButton(width: 48, height: 36)
                }
                .padding(.horizontal, 24)
            } else {
                HStack(spacing: 0) {
                    leading()
                        .frame(width: 56, height: 44, alignment: .leading)

                    Spacer()

                    previousButton

                    Spacer()

                    playPauseButton

                    Spacer()

                    nextButton

                    Spacer()

                    queueButton(width: 56, height: 44)
                }
                .padding(.horizontal, 20)
            }
        }
        .foregroundStyle(ink)
        .padding(.bottom, max(12, safeBottom > 0 ? 6 : 16))
    }

    private var previousButton: some View {
        let canPrev = player.queue.previous != nil || player.canRestartCurrentTrack || player.repeatMode == .all
        return Button {
            ui.hapticTrigger += 1
            onInteraction()
            player.previous()
        } label: {
            Image(systemName: "backward.fill")
                .font(.system(size: 20))
                .opacity(canPrev ? 1.0 : 0.36)
                .frame(width: 46, height: 44)
                .contentShape(Rectangle())
                .shadow(color: darkInk ? .clear : .black.opacity(0.45), radius: 5, y: 1)
        }
        .buttonStyle(.plain)
        .accessibilityLabel("上一首")
    }

    private var playPauseButton: some View {
        Button {
            ui.hapticTrigger += 1
            onInteraction()
            player.toggle()
        } label: {
            Image(systemName: player.wantsPlayback ? "pause.fill" : "play.fill")
                .font(.system(size: 20, weight: .semibold))
                .offset(x: player.wantsPlayback ? 0 : 1.5)
                .frame(width: 48, height: 48)
                .background(ink.opacity(darkInk ? 0.12 : 0.18), in: .circle)
                .overlay(Circle().strokeBorder(ink.opacity(darkInk ? 0.18 : 0.24), lineWidth: 0.5))
                .contentShape(Circle())
                .shadow(color: darkInk ? .clear : .black.opacity(0.32), radius: 10, y: 3)
        }
        .buttonStyle(.plain)
        .accessibilityLabel(player.wantsPlayback ? "暂停" : "播放")
    }

    private var nextButton: some View {
        let canNext = player.queue.next != nil || player.repeatMode == .all
        return Button {
            ui.hapticTrigger += 1
            onInteraction()
            player.next()
        } label: {
            Image(systemName: "forward.fill")
                .font(.system(size: 20))
                .opacity(canNext ? 1.0 : 0.36)
                .frame(width: 46, height: 44)
                .contentShape(Rectangle())
                .shadow(color: darkInk ? .clear : .black.opacity(0.45), radius: 5, y: 1)
        }
        .buttonStyle(.plain)
        .disabled(!canNext)
        .accessibilityLabel("下一首")
    }

    private func queueButton(width: CGFloat, height: CGFloat) -> some View {
        Button {
            ui.hapticTrigger += 1
            onInteraction()
            ui.showsQueue = true
        } label: {
            Image(systemName: "list.bullet")
                .font(.system(size: 19, weight: .medium))
                .foregroundStyle(ink.opacity(0.88))
                .frame(width: width, height: height, alignment: .trailing)
                .contentShape(Rectangle())
                .shadow(color: darkInk ? .clear : .black.opacity(0.45), radius: 5, y: 1)
        }
        .buttonStyle(.plain)
        .accessibilityLabel("播放列表")
    }
}

struct NowPlayingLyricsToggleKey: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState

    private var mode: PlayerDisplayMode { store.preferredPlayerMode }

    var body: some View {
        Button {
            ui.hapticTrigger += 1
            let next: PlayerDisplayMode = mode == .lyrics ? .cover : .lyrics
            ui.setMode(next, store: store)
            if next == .lyrics, let song = store.player.current { store.ensureLyricsLoaded(for: song) }
        } label: {
            Image(systemName: mode == .lyrics ? "quote.bubble.fill" : "quote.bubble")
                .font(.system(size: 19, weight: .medium))
                .foregroundStyle(mode == .lyrics ? YinqiTheme.amberOnDark : .white.opacity(0.88))
                .frame(width: 46, height: 44)
                .contentShape(Rectangle())
                .shadow(color: .black.opacity(0.45), radius: 5, y: 1)
        }
        .buttonStyle(.plain)
        .accessibilityLabel(mode == .lyrics ? "返回封面" : "显示歌词")
    }
}

struct NowPlayingPlayerMoreMenu: View {
    let song: Song
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState

    @Environment(\.openURL) private var openURL
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let player = store.player
        Menu {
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
            Divider()
            Button {
                ui.setMode(.art, store: store)
            } label: {
                Label("曲绘", systemImage: "photo.artframe")
            }
            Button {
                ui.setMode(.art, store: store)
                ui.openCreatorOverlay(reduceMotion: reduceMotion)
            } label: {
                let defaultCount = max(1, store.songArtSettings?.drawCount ?? 1)
                Label(defaultCount > 1 ? "画曲绘（默认 \(defaultCount) 张）" : "画曲绘", systemImage: "sparkles")
            }
            if let mv = store.currentMV, let url = mv.watchURL {
                Button {
                    openURL(url)
                } label: {
                    Label("观看 MV", systemImage: "play.tv")
                }
            }
            Menu("睡眠定时") {
                ForEach([15, 30, 45, 60], id: \.self) { mins in
                    Button("\(mins) 分钟") {
                        player.setSleepTimer(minutes: mins)
                        store.showToast("将于 \(mins) 分钟后停止播放")
                    }
                }
                Button("本曲结束后停止") {
                    player.setSleepAfterCurrentTrack()
                    store.showToast("本曲结束后停止播放")
                }
                if player.sleepUntil != nil || player.sleepAfterCurrentTrack {
                    Divider()
                    Button("关闭定时", role: .destructive) { player.clearSleepTimer() }
                }
            }
        } label: {
            Image(systemName: "ellipsis")
                .font(.system(size: 16, weight: .semibold))
                .foregroundStyle(.white)
                .frame(width: 36, height: 36)
                .glassEffect(.regular.interactive(), in: .circle)
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
        }
        .accessibilityLabel("播放选项")
    }
}

struct NowPlayingLyricsOptionsMenu: View {
    let song: Song
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState

    var body: some View {
        let isHidden = store.currentLyricsSongID == song.id && store.currentLyrics?.isHidden == true
        Menu {
            Toggle("显示译文", isOn: $store.showLyricTranslation)
            Button {
                ui.showsLyricCandidates = true
            } label: {
                Label("更换歌词", systemImage: "magnifyingglass")
            }
            Button {
                ui.hapticTrigger += 1
                ui.isTuningLyricOffset.toggle()
            } label: {
                Label(
                    ui.isTuningLyricOffset ? "收起时间轴微调" : "微调歌词时间轴（\(String(format: "%+.1f", store.lyricOffsetSeconds))s）",
                    systemImage: "slider.horizontal.3"
                )
            }
            Divider()
            Button {
                store.setLyricsHidden(for: song, hidden: !isHidden)
            } label: {
                Label(isHidden ? "恢复歌词显示" : "标为纯音乐（隐藏歌词）", systemImage: isHidden ? "text.quote" : "music.note")
            }
        } label: {
            Image(systemName: "ellipsis")
                .font(.system(size: 16, weight: .semibold))
                .foregroundStyle(.white)
                .frame(width: 36, height: 36)
                .glassEffect(.regular.interactive(), in: .circle)
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
        }
        .accessibilityLabel("歌词选项")
    }
}

struct AirPlayPicker: UIViewRepresentable {
    func makeUIView(context: Context) -> AVRoutePickerView {
        let picker = AVRoutePickerView()
        picker.tintColor = UIColor.white.withAlphaComponent(0.85)
        picker.activeTintColor = UIColor(YinqiTheme.amberOnDark)
        picker.accessibilityLabel = "AirPlay 投放"
        return picker
    }

    func updateUIView(_ uiView: AVRoutePickerView, context: Context) {}
}
