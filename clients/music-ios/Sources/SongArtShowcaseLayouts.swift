import Nuke
import NukeUI
import SwiftUI

// MARK: - Editorial Colophon (沉浸全幅的三变体唱片落款：歌名 · 歌手 · 专辑名)

/// 沉浸全幅模式下的克制落款排版：控制栏淡出后优雅浮现，按曲目/画面构图自动变化三套版式，
/// 自动避开竖排诗笺占用的边栏，并按画面顶缘明暗切换暖白/墨黑字色。
struct SongArtEditorialColophonView: View {
    let song: Song
    let activeArt: SongArtImage?
    let activeStory: SongArtStory?
    let profile: SongArtVisualProfile
    let lyricStyle: ArtLyricStyle
    let safeTop: CGFloat

    private var colophonStyle: SongArtColophonStyle {
        SongArtColophonStyle.resolved(
            forSongID: song.id,
            imageID: activeArt?.imageId,
            lyricStyleIsVertical: lyricStyle == .vertical
        )
    }

    private var isBrightTop: Bool { profile.isBrightTopBackdrop }
    private var ink: Color {
        isBrightTop
            ? Color(red: 28 / 255, green: 27 / 255, blue: 25 / 255)
            : Color(red: 255 / 255, green: 253 / 255, blue: 248 / 255)
    }
    private var opticalShadow: Color {
        isBrightTop ? .white.opacity(0.45) : .black.opacity(0.55)
    }

    private var cleanArtist: String {
        song.artist.trimmingCharacters(in: .whitespacesAndNewlines)
    }
    private var cleanAlbum: String {
        song.album.trimmingCharacters(in: .whitespacesAndNewlines)
    }
    private var artistAlbumLine: String {
        var parts: [String] = []
        if !cleanArtist.isEmpty { parts.append(cleanArtist) }
        if !cleanAlbum.isEmpty && cleanAlbum != song.title { parts.append(cleanAlbum) }
        if activeStory == nil {
            if let form = activeArt?.formLabel?.trimmingCharacters(in: .whitespacesAndNewlines), !form.isEmpty {
                parts.append(form)
            }
            if let style = activeArt?.styleLabel?.trimmingCharacters(in: .whitespacesAndNewlines), !style.isEmpty {
                parts.append(style)
            }
        }
        return parts.joined(separator: " · ")
    }

    /// 避让竖排歌词所占侧边：竖排靠右则落款靠左，竖排靠左则落款靠右
    private var anchorTrailing: Bool {
        if lyricStyle == .vertical {
            return profile.preferredEdge == .leading
        }
        return colophonStyle == .swiss
    }

    var body: some View {
        let alignment: Alignment = anchorTrailing ? .topTrailing : .topLeading
        Group {
            switch colophonStyle {
            case .mincho:
                editorialMagazineHeader
            case .swiss:
                swissTrackHeader
            case .verticalStamp:
                minimalCaptionHeader
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: alignment)
        .padding(.top, 10)
        .padding(.horizontal, 22)
        .allowsHitTesting(false)
    }

    /// 现代横排无衬线杂志排版（彻底弃用旧明朝印章与竖排中文装饰）
    private var editorialMagazineHeader: some View {
        let hAlign: HorizontalAlignment = anchorTrailing ? .trailing : .leading
        return VStack(alignment: hAlign, spacing: 3) {
            if !artistAlbumLine.isEmpty {
                Text(artistAlbumLine)
                    .font(.system(size: 10.5, weight: .semibold))
                    .tracking(0.6)
                    .foregroundStyle(ink.opacity(0.66))
                    .lineLimit(1)
            }
            Text(song.title)
                .font(.system(size: 17, weight: .bold))
                .tracking(-0.35)
                .foregroundStyle(ink.opacity(0.95))
                .lineLimit(1)
        }
        .shadow(color: opticalShadow, radius: 10, y: 2)
    }

    private var swissTrackHeader: some View {
        let hAlign: HorizontalAlignment = anchorTrailing ? .trailing : .leading
        return VStack(alignment: hAlign, spacing: 2.5) {
            Text(song.title)
                .font(.system(size: 15, weight: .semibold))
                .tracking(-0.25)
                .foregroundStyle(ink.opacity(0.92))
                .lineLimit(1)
            if !artistAlbumLine.isEmpty {
                Text(artistAlbumLine)
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(ink.opacity(0.64))
                    .lineLimit(1)
            }
        }
        .shadow(color: opticalShadow, radius: 9, y: 1.5)
    }

    private var minimalCaptionHeader: some View {
        let hAlign: HorizontalAlignment = anchorTrailing ? .trailing : .leading
        return VStack(alignment: hAlign, spacing: 2) {
            Text(song.title)
                .font(.system(size: 16, weight: .semibold))
                .tracking(-0.3)
                .foregroundStyle(ink.opacity(0.92))
                .lineLimit(1)
            if !cleanArtist.isEmpty {
                Text(cleanArtist)
                    .font(.system(size: 11.5, weight: .regular))
                    .foregroundStyle(ink.opacity(0.66))
                    .lineLimit(1)
            }
        }
        .shadow(color: opticalShadow, radius: 9, y: 1.5)
    }
}

// MARK: - Shared Multi-Line Editorial Lyric Stage (展廊装裱 & 杂志双幕共用歌词舞台)

struct SongArtShowcaseLyricBlock: View {
    @Bindable var store: YinqiStore
    let style: ArtLyricStyle
    let showSurroundingLines: Bool
    let maxVerticalHeight: CGFloat

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var activeIndex: Int?
    private var player: MusicPlayer { store.player }
    private var items: [LyricDisplayItem] { store.currentLyricItems }
    private var warmWhite: Color { Color(red: 255 / 255, green: 253 / 255, blue: 248 / 255) }

    private func lyricTime(at date: Date) -> Double {
        let baseSec = player.isPlaying ? player.interpolatedPosition(at: date) : player.position
        return (baseSec + store.lyricOffsetSeconds) * 1000.0
    }

    private func adjacentPlayableLine(from activeIdx: Int, delta: Int) -> String? {
        var cursor = activeIdx + delta
        while items.indices.contains(cursor) {
            if let text = items[cursor].lineText, !text.isEmpty, !items[cursor].isCredit {
                return text
            }
            cursor += delta
        }
        return nil
    }

    var body: some View {
        if style == .pureArt {
            EmptyView()
        } else {
            let resolvedIdx = activeIndex.flatMap { items.indices.contains($0) ? $0 : nil }
                ?? items.firstIndex(where: \.isPlayableLine)
            let item = resolvedIdx.map { items[$0] }
            let prevText = resolvedIdx.flatMap { adjacentPlayableLine(from: $0, delta: -1) }
            let nextText = resolvedIdx.flatMap { adjacentPlayableLine(from: $0, delta: 1) }

            Group {
                if let item, case .line(let text, let translation, _, _, let words) = item.kind {
                    if style == .vertical {
                        HStack(alignment: .bottom, spacing: 14) {
                            VStack(alignment: .leading, spacing: 6) {
                                Spacer(minLength: 0)
                                if store.showLyricTranslation, let translation, !translation.isEmpty {
                                    Text(verbatim: translation)
                                        .font(.system(size: 13.5, weight: .medium))
                                        .foregroundStyle(warmWhite.opacity(0.74))
                                        .lineSpacing(3)
                                        .lineLimit(3)
                                        .fixedSize(horizontal: false, vertical: true)
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)

                            HStack(alignment: .top, spacing: 12) {
                                if let prevText, showSurroundingLines {
                                    ArtVerticalText(
                                        text: prevText,
                                        color: warmWhite.opacity(0.34),
                                        maxHeight: maxVerticalHeight,
                                        fontSize: 15.5
                                    )
                                }
                                ArtVerticalText(
                                    text: text,
                                    color: warmWhite.opacity(0.96),
                                    maxHeight: maxVerticalHeight,
                                    fontSize: 18.5
                                )
                            }
                        }
                        .id("sv-\(item.id)")
                        .transition(.opacity)
                    } else {
                        let isCJK = ArtPhraseSplitter.containsCJK(text)
                        let lineFont: Font = isCJK ? LyricTypography.mincho(size: 21.5) : .system(size: 20.5, weight: .bold)
                        TimelineView(.animation(paused: !player.isPlaying || reduceMotion)) { tick in
                            let nowMS = lyricTime(at: tick.date)
                            let effectiveNowMS = !player.isPlaying ? ((item.startMS ?? 0) + 60_000) : nowMS
                            VStack(alignment: .leading, spacing: 6) {
                                if let prevText {
                                    Text(verbatim: prevText)
                                        .font(.system(size: 14, weight: .medium))
                                        .foregroundStyle(warmWhite.opacity(0.32))
                                        .lineLimit(1)
                                }
                                if item.hasRuby {
                                    RubyLyricFlowView(
                                        segments: item.rubySegments,
                                        font: lineFont,
                                        fontSize: isCJK ? 21.5 : 20.5,
                                        tracking: isCJK ? 0.3 : -0.3,
                                        alignment: .leading,
                                        color: warmWhite,
                                        rubyColor: warmWhite.opacity(0.76),
                                        words: words,
                                        lineStartMS: item.startMS,
                                        nowMS: effectiveNowMS,
                                        isActive: true,
                                        reduceMotion: reduceMotion
                                    )
                                } else if words.isEmpty || item.startMS == nil || !player.isPlaying {
                                    Text(verbatim: text)
                                        .font(lineFont)
                                        .tracking(isCJK ? 0.3 : -0.3)
                                        .lineSpacing(4)
                                        .foregroundStyle(warmWhite)
                                        .lineLimit(3)
                                        .fixedSize(horizontal: false, vertical: true)
                                } else {
                                    HakoniwaActiveLyricText(
                                        text: text,
                                        words: words,
                                        lineStartMS: item.startMS,
                                        lineEndMS: item.endMS,
                                        nowMS: effectiveNowMS,
                                        font: lineFont,
                                        fontSize: isCJK ? 21.5 : 20.5,
                                        tracking: isCJK ? 0.3 : -0.3,
                                        lineSpacing: 4,
                                        alignment: .leading,
                                        ink: .warmWhite,
                                        reduceMotion: reduceMotion,
                                        showsOpticalShadows: false,
                                        lineLimit: 3
                                    )
                                }
                                if store.showLyricTranslation, let translation, !translation.isEmpty {
                                    Text(verbatim: translation)
                                        .font(.system(size: 13.5, weight: .medium))
                                        .foregroundStyle(warmWhite.opacity(0.74))
                                        .lineLimit(2)
                                        .fixedSize(horizontal: false, vertical: true)
                                }
                                if showSurroundingLines, let nextText {
                                    Text(verbatim: nextText)
                                        .font(.system(size: 14, weight: .medium))
                                        .foregroundStyle(warmWhite.opacity(0.38))
                                        .lineLimit(1)
                                        .padding(.top, 2)
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .id("sd-\(item.id)")
                        .transition(.opacity)
                    }
                } else if let item, case .interlude(let untilMS) = item.kind {
                    TimelineView(.animation(paused: !player.isPlaying || reduceMotion)) { tick in
                        let secs = player.interpolatedPosition(at: tick.date)
                        let pulse = (store.currentAudioIntel?.songID == player.current?.id)
                            ? (store.currentAudioIntel?.beatPulse(at: secs) ?? 0)
                            : 0
                        HakoniwaInterludeDots(
                            startMS: item.startMS ?? 0,
                            untilMS: untilMS,
                            nowMS: lyricTime(at: tick.date),
                            ink: .warmWhite,
                            dotSize: 8,
                            alignment: .leading,
                            showsShadow: false,
                            reduceMotion: reduceMotion,
                            beatPulse: pulse
                        )
                    }
                    .frame(height: 26)
                }
            }
            .animation(reduceMotion ? nil : .easeInOut(duration: 0.24), value: item?.id)
            .background {
                TimelineView(.animation(minimumInterval: 1.0 / 60.0, paused: !player.isPlaying)) { tick in
                    let secs = player.interpolatedPosition(at: tick.date)
                    let resolved = LyricModel.activeIndex(in: items, atSeconds: secs, offsetSeconds: store.lyricOffsetSeconds)
                    Color.clear
                        .frame(width: 0, height: 0)
                        .onChange(of: resolved, initial: true) { _, next in
                            if activeIndex != next { activeIndex = next }
                        }
                }
                .allowsHitTesting(false)
            }
        }
    }
}

// MARK: - Mode B: Gallery Mat View (新界面 #1 · 展廊装裱)

/// 美术馆实体装裱界面：完整比例无裁切呈现曲绘原图（横图/竖图一像素不切），
/// 柔光氛围墙铺底，下方独立展签（歌名 · 歌手 · 专辑 · 画风）与零遮挡歌词舞台。
struct SongArtGalleryMatView: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let arts: [SongArtImage]
    let currentArt: SongArtImage?
    let activeStory: SongArtStory?
    let activeStoryScene: SongArtStoryScene?
    let lyricStyle: ArtLyricStyle
    let showChrome: Bool
    let canvasSize: CGSize
    let safeTop: CGFloat
    let safeBottom: CGFloat
    let onTapCanvas: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency

    private var song: Song? { store.player.current }
    private var warmWhite: Color { Color(red: 255 / 255, green: 253 / 255, blue: 248 / 255) }

    private var activeIDBinding: Binding<Int> {
        Binding(
            get: { ui.selectedArtID ?? arts.first?.imageId ?? 0 },
            set: { newID in
                if ui.selectedArtID != newID { ui.selectedArtID = newID }
            }
        )
    }

    private func resolvedURL(_ path: String?) -> URL? {
        guard let path else { return nil }
        return resolveSongArtMediaURL(path, http: store.library.http)
    }

    private var styleBadge: String {
        if let story = activeStory {
            let cur = activeStoryScene?.sceneNo ?? max(1, story.readyCount)
            let tot = max(story.sceneCount, story.scenes.count, 1)
            return "故事 \(cur)/\(tot)"
        }
        return [currentArt?.formLabel, currentArt?.styleLabel]
            .compactMap { $0?.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
            .joined(separator: " · ")
    }

    private var activeFrameAspect: CGFloat {
        if let w = currentArt?.width, let h = currentArt?.height, w > 0, h > 0 {
            return CGFloat(w) / CGFloat(h)
        }
        if let sz = ui.activeArtUIImage?.size, sz.width > 0, sz.height > 0 {
            return sz.width / sz.height
        }
        if let sz = store.player.artwork?.size, sz.width > 0, sz.height > 0 {
            return sz.width / sz.height
        }
        return 0.67
    }

    var body: some View {
        let topPad = max(safeTop + (showChrome ? 58 : 18), 54)
        let bottomPad: CGFloat = showChrome ? max(safeBottom + 172, 188) : max(safeBottom + 24, 34)
        let maxFrameH = max(180, canvasSize.height - topPad - bottomPad - (lyricStyle == .pureArt ? 96 : 210))
        let availW = max(120, canvasSize.width - 44)
        let clampedAspect = max(0.42, min(2.4, activeFrameAspect))
        let fittedFrameH = min(maxFrameH, max(168, (availW / clampedAspect).rounded()))

        ZStack {
            // Pre-baked 192x192 optical backdrop (zero live full-screen radius-56 GPU blur)
            AmbientCoverBackdrop(
                artwork: ui.activeArtUIImage ?? store.player.backdropArtwork ?? store.player.artwork,
                palette: ui.effectivePalette(store: store),
                moving: false,
                showArtwork: !reduceTransparency,
                saturation: 0.88,
                dimTop: 0.40,
                dimMiddle: 0.46,
                dimBottom: 0.54
            )

            VStack(alignment: .leading, spacing: 0) {
                Spacer(minLength: 0)

                // 完整比例无裁切装裱画框（紧贴下方展签，横图/竖图一像素不切）
                Group {
                    if let scene = activeStoryScene, scene.isReady {
                        matImageCard(thumbPath: scene.thumbUrl, fullPath: scene.url, maxHeight: fittedFrameH, isActive: true) { img in
                            ui.analyzeActiveStoryScene(scene: scene, image: img, canvasSize: canvasSize, reduceMotion: reduceMotion)
                        }
                    } else if arts.count > 1 {
                        TabView(selection: activeIDBinding) {
                            ForEach(arts) { art in
                                let isActive = (art.imageId == currentArt?.imageId)
                                matImageCard(thumbPath: art.thumbUrl, fullPath: art.url, maxHeight: fittedFrameH, isActive: isActive) { img in
                                    ui.analyzeActiveArt(art: art, image: img, canvasSize: canvasSize, store: store, reduceMotion: reduceMotion)
                                }
                                .tag(art.imageId)
                            }
                        }
                        .tabViewStyle(.page(indexDisplayMode: .never))
                        .frame(height: fittedFrameH)
                    } else if let art = currentArt {
                        matImageCard(thumbPath: art.thumbUrl, fullPath: art.url, maxHeight: fittedFrameH, isActive: true) { img in
                            ui.analyzeActiveArt(art: art, image: img, canvasSize: canvasSize, store: store, reduceMotion: reduceMotion)
                        }
                    } else if let cover = store.player.artwork {
                        Image(uiImage: cover)
                            .resizable()
                            .scaledToFit()
                            .frame(maxWidth: .infinity, maxHeight: fittedFrameH)
                            .clipShape(.rect(cornerRadius: 14, style: .continuous))
                    }
                }
                .frame(maxWidth: .infinity, alignment: .center)

                // 美术馆展签标牌（歌名 · 歌手 · 专辑 · 画风）
                if let song {
                    VStack(alignment: .leading, spacing: 10) {
                        Rectangle()
                            .fill(Color.white.opacity(0.16))
                            .frame(height: 0.5)

                        HStack(alignment: .firstTextBaseline, spacing: 10) {
                            VStack(alignment: .leading, spacing: 3) {
                                Text(song.title)
                                    .font(.system(size: 19, weight: .bold))
                                    .tracking(-0.35)
                                    .foregroundStyle(warmWhite)
                                    .lineLimit(1)

                                let subMeta: String = {
                                    var parts: [String] = []
                                    if !song.artist.isEmpty { parts.append(song.artist) }
                                    let alb = song.album.trimmingCharacters(in: .whitespacesAndNewlines)
                                    if !alb.isEmpty && alb != song.title { parts.append(alb) }
                                    return parts.joined(separator: " · ")
                                }()
                                if !subMeta.isEmpty {
                                    Text(subMeta)
                                        .font(.caption.weight(.medium))
                                        .foregroundStyle(warmWhite.opacity(0.64))
                                        .lineLimit(1)
                                }
                            }
                            Spacer(minLength: 8)
                            if !styleBadge.isEmpty {
                                Text(styleBadge)
                                    .font(.caption2.weight(.semibold))
                                    .foregroundStyle(YinqiTheme.amberOnDark)
                                    .lineLimit(1)
                            }
                        }
                    }
                    .padding(.top, 16)
                }

                // 零遮挡歌词区
                if lyricStyle != .pureArt {
                    SongArtShowcaseLyricBlock(
                        store: store,
                        style: lyricStyle,
                        showSurroundingLines: false,
                        maxVerticalHeight: min(176, max(120, canvasSize.height * 0.22))
                    )
                    .padding(.top, 16)
                }

                Spacer(minLength: 0)
            }
            .padding(.horizontal, 22)
            .padding(.top, topPad)
            .padding(.bottom, bottomPad)
            .contentShape(Rectangle())
            .onTapGesture(perform: onTapCanvas)
        }
        .frame(width: canvasSize.width, height: canvasSize.height)
        .clipped()
        .ignoresSafeArea()
        .animation(reduceMotion ? nil : .easeOut(duration: 0.20), value: showChrome)
    }

    @ViewBuilder
    private func matImageCard(
        thumbPath: String?,
        fullPath: String?,
        maxHeight: CGFloat,
        isActive: Bool,
        onLoaded: @escaping (UIImage) -> Void
    ) -> some View {
        let thumbURL = resolvedURL(thumbPath)
        let fullURL = resolvedURL(fullPath)
        ZStack {
            if let url = fullURL ?? thumbURL {
                let maxPx = CGSize(
                    width: max(960, min(2048, ceil(canvasSize.width * 3 / 64) * 64)),
                    height: max(960, min(2048, ceil(maxHeight * 3 / 64) * 64))
                )
                let req = ImageRequest(
                    url: url,
                    processors: [.resize(size: maxPx, unit: .pixels, contentMode: .aspectFit, upscale: false)]
                )
                LazyImage(request: req) { state in
                    if let img = state.image {
                        img
                            .resizable()
                            .scaledToFit()
                            .clipShape(.rect(cornerRadius: 14, style: .continuous))
                            .overlay(
                                RoundedRectangle(cornerRadius: 14, style: .continuous)
                                    .strokeBorder(.white.opacity(0.16), lineWidth: 0.5)
                            )
                            .shadow(color: .black.opacity(0.46), radius: 22, y: 12)
                            .task(id: "mat-\(url.absoluteString)-\(state.imageContainer != nil)-\(isActive)") {
                                if isActive, let uiImg = state.imageContainer?.image {
                                    onLoaded(uiImg)
                                }
                            }
                    } else if let thumbURL, thumbURL != url {
                        LazyImage(url: thumbURL) { tState in
                            if let tImg = tState.image {
                                tImg
                                    .resizable()
                                    .scaledToFit()
                                    .clipShape(.rect(cornerRadius: 14, style: .continuous))
                            }
                        }
                        .pipeline(store.library.imagePipeline)
                    } else {
                        RoundedRectangle(cornerRadius: 14, style: .continuous)
                            .fill(Color.white.opacity(0.06))
                            .frame(height: min(maxHeight, 240))
                    }
                }
                .pipeline(store.library.imagePipeline)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: maxHeight, alignment: .bottom)
    }
}

// MARK: - Mode C: Editorial Split View (新界面 #2 · 杂志双幕)

/// 杂志画报双幕界面：上半屏 56% 全幅无边曲绘自然羽化融进下半屏 44% 提取主色暗绒舞台，
/// 下半屏兼具唱片目录落款（专辑眉标 + 歌名 + 歌手）与 3 行连贯柔光跟唱歌词 / 竖排诗笺。
struct SongArtEditorialSplitView: View {
    @Bindable var store: YinqiStore
    @Bindable var ui: NowPlayingUIState
    let arts: [SongArtImage]
    let currentArt: SongArtImage?
    let activeStory: SongArtStory?
    let activeStoryScene: SongArtStoryScene?
    let lyricStyle: ArtLyricStyle
    let showChrome: Bool
    let canvasSize: CGSize
    let safeBottom: CGFloat
    let onTapCanvas: () -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var song: Song? { store.player.current }
    private var warmWhite: Color { Color(red: 255 / 255, green: 253 / 255, blue: 248 / 255) }
    private var deepVelvet: Color { Color(red: 17 / 255, green: 16 / 255, blue: 15 / 255) }

    private var activeIDBinding: Binding<Int> {
        Binding(
            get: { ui.selectedArtID ?? arts.first?.imageId ?? 0 },
            set: { newID in
                if ui.selectedArtID != newID { ui.selectedArtID = newID }
            }
        )
    }

    private func resolvedURL(_ path: String?) -> URL? {
        guard let path else { return nil }
        return resolveSongArtMediaURL(path, http: store.library.http)
    }

    var body: some View {
        let heroRatio: CGFloat = (lyricStyle == .pureArt) ? 0.66 : (showChrome ? 0.44 : 0.54)
        let heroHeight = max(230, canvasSize.height * heroRatio)
        let bottomPad: CGFloat = showChrome ? max(safeBottom + 166, 180) : max(safeBottom + 24, 34)
        let palette = ui.effectivePalette(store: store)

        ZStack(alignment: .top) {
            // 深色丝绒画布 + 极柔提取色晕
            deepVelvet.ignoresSafeArea()
            LinearGradient(
                colors: [palette.topLeading.opacity(0.24), deepVelvet, Color(red: 13 / 255, green: 12 / 255, blue: 11 / 255)],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )
            .ignoresSafeArea()

            VStack(spacing: 0) {
                // 上半屏全幅无边画幕 + 底部羽化渐变（零遮挡，100% 畅快横滑切换曲绘）
                ZStack(alignment: .bottom) {
                    Group {
                        if let scene = activeStoryScene, scene.isReady {
                            splitHeroImage(thumbPath: scene.thumbUrl, fullPath: scene.url, height: heroHeight, isActive: true) { img in
                                ui.analyzeActiveStoryScene(scene: scene, image: img, canvasSize: canvasSize, reduceMotion: reduceMotion)
                            }
                        } else if arts.count > 1 {
                            TabView(selection: activeIDBinding) {
                                ForEach(arts) { art in
                                    let isActive = (art.imageId == currentArt?.imageId)
                                    splitHeroImage(thumbPath: art.thumbUrl, fullPath: art.url, height: heroHeight, isActive: isActive) { img in
                                        ui.analyzeActiveArt(art: art, image: img, canvasSize: canvasSize, store: store, reduceMotion: reduceMotion)
                                    }
                                    .tag(art.imageId)
                                }
                            }
                            .tabViewStyle(.page(indexDisplayMode: .never))
                            .frame(width: canvasSize.width, height: heroHeight)
                        } else if let art = currentArt {
                            splitHeroImage(thumbPath: art.thumbUrl, fullPath: art.url, height: heroHeight, isActive: true) { img in
                                ui.analyzeActiveArt(art: art, image: img, canvasSize: canvasSize, store: store, reduceMotion: reduceMotion)
                            }
                        } else if let cover = store.player.artwork {
                            Image(uiImage: cover)
                                .resizable()
                                .scaledToFill()
                                .frame(width: canvasSize.width, height: heroHeight)
                                .clipped()
                                .contentShape(Rectangle())
                                .onTapGesture(perform: onTapCanvas)
                        }
                    }

                    // 顶缘轻保护 + 底缘丝滑羽化衔接下半屏
                    LinearGradient(
                        stops: [
                            .init(color: deepVelvet.opacity(0.26), location: 0.0),
                            .init(color: .clear, location: 0.24),
                            .init(color: .clear, location: 0.56),
                            .init(color: deepVelvet.opacity(0.78), location: 0.86),
                            .init(color: deepVelvet, location: 1.0)
                        ],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                    .allowsHitTesting(false)
                }
                .frame(width: canvasSize.width, height: heroHeight)
                .clipped()

                // 下半屏杂志排版舞台（独立不压盖上方画幕）
                VStack(alignment: .leading, spacing: 0) {
                    if let song {
                        HStack(alignment: .bottom, spacing: 10) {
                            VStack(alignment: .leading, spacing: 3) {
                                let alb = song.album.trimmingCharacters(in: .whitespacesAndNewlines)
                                if !alb.isEmpty && alb != song.title {
                                    Text(alb)
                                        .font(.system(size: 10.5, weight: .semibold))
                                        .tracking(1.2)
                                        .textCase(.uppercase)
                                        .foregroundStyle(YinqiTheme.amberOnDark.opacity(0.90))
                                        .lineLimit(1)
                                }
                                Text(song.title)
                                    .font(.system(size: 20, weight: .bold))
                                    .tracking(-0.35)
                                    .foregroundStyle(warmWhite)
                                    .lineLimit(1)
                            }
                            Spacer(minLength: 8)
                            VStack(alignment: .trailing, spacing: 2) {
                                if !song.artist.isEmpty {
                                    Text(song.artist)
                                        .font(.caption.weight(.semibold))
                                        .foregroundStyle(warmWhite.opacity(0.68))
                                        .lineLimit(1)
                                }
                                let splitArtMeta = [currentArt?.formLabel, currentArt?.styleLabel]
                                    .compactMap { $0?.trimmingCharacters(in: .whitespacesAndNewlines) }
                                    .filter { !$0.isEmpty }
                                    .joined(separator: " · ")
                                if !splitArtMeta.isEmpty {
                                    Text(splitArtMeta)
                                        .font(.caption2)
                                        .foregroundStyle(warmWhite.opacity(0.46))
                                        .lineLimit(1)
                                }
                            }
                        }
                        .padding(.bottom, 12)

                        Rectangle()
                            .fill(Color.white.opacity(0.12))
                            .frame(height: 0.5)
                    }

                    if lyricStyle != .pureArt {
                        SongArtShowcaseLyricBlock(
                            store: store,
                            style: lyricStyle,
                            showSurroundingLines: !showChrome,
                            maxVerticalHeight: min(210, max(130, canvasSize.height * 0.25))
                        )
                        .padding(.top, 14)
                    }

                    Spacer(minLength: 0)
                }
                .padding(.top, 2)
                .padding(.horizontal, 22)
                .padding(.bottom, bottomPad)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
                .contentShape(Rectangle())
                .onTapGesture(perform: onTapCanvas)
            }
            .frame(width: canvasSize.width, height: canvasSize.height, alignment: .top)
        }
        .frame(width: canvasSize.width, height: canvasSize.height)
        .clipped()
        .ignoresSafeArea()
        .animation(reduceMotion ? nil : .easeOut(duration: 0.22), value: showChrome)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.22), value: lyricStyle)
    }

    @ViewBuilder
    private func splitHeroImage(
        thumbPath: String?,
        fullPath: String?,
        height: CGFloat,
        isActive: Bool,
        onLoaded: @escaping (UIImage) -> Void
    ) -> some View {
        let thumbURL = resolvedURL(thumbPath)
        let fullURL = resolvedURL(fullPath)
        ZStack {
            if let thumbURL {
                LazyImage(url: thumbURL) { state in
                    if let img = state.image {
                        img
                            .resizable()
                            .scaledToFill()
                            .frame(width: canvasSize.width, height: height)
                            .clipped()
                    }
                }
                .pipeline(store.library.imagePipeline)
            }
            if let fullURL {
                let maxPx = CGSize(
                    width: max(960, min(2048, ceil(canvasSize.width * 3 / 64) * 64)),
                    height: max(960, min(2048, ceil(height * 3 / 64) * 64))
                )
                let req = ImageRequest(
                    url: fullURL,
                    processors: [.resize(size: maxPx, unit: .pixels, contentMode: .aspectFit, upscale: false)]
                )
                LazyImage(request: req) { state in
                    if let img = state.image {
                        img
                            .resizable()
                            .scaledToFill()
                            .frame(width: canvasSize.width, height: height)
                            .clipped()
                            .task(id: "split-\(fullURL.absoluteString)-\(state.imageContainer != nil)-\(isActive)") {
                                if isActive, let uiImg = state.imageContainer?.image {
                                    onLoaded(uiImg)
                                }
                            }
                    }
                }
                .pipeline(store.library.imagePipeline)
            }
        }
        .frame(width: canvasSize.width, height: height)
        .clipped()
        .contentShape(Rectangle())
        .onTapGesture(perform: onTapCanvas)
    }
}

// MARK: - Song Art Creation Params Sheet (iOS 曲绘创作参数面板)

struct SongArtCreationParamsSheet: View {
    let title: String
    let artist: String
    let params: [SongArtCreationParam]

    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(title.isEmpty ? "曲绘作品" : title)
                            .font(.headline)
                            .foregroundStyle(YinqiTheme.warmWhite)
                        if !artist.isEmpty {
                            Text(artist)
                                .font(.subheadline)
                                .foregroundStyle(YinqiTheme.warmWhite.opacity(0.62))
                        }
                    }

                    Rectangle()
                        .fill(Color.white.opacity(0.10))
                        .frame(height: 0.5)

                    if params.isEmpty {
                        Text("这幅旧作未记录详细创作参数")
                            .font(.subheadline)
                            .foregroundStyle(YinqiTheme.warmWhite.opacity(0.56))
                            .padding(.vertical, 8)
                    } else {
                        VStack(alignment: .leading, spacing: 0) {
                            ForEach(Array(params.enumerated()), id: \.element.id) { idx, item in
                                HStack(alignment: .firstTextBaseline, spacing: 14) {
                                    Text(item.label)
                                        .font(.footnote.weight(.medium))
                                        .foregroundStyle(YinqiTheme.warmWhite.opacity(0.56))
                                        .frame(width: 78, alignment: .leading)
                                    Text(item.value)
                                        .font(.subheadline.weight(.medium).monospacedDigit())
                                        .foregroundStyle(YinqiTheme.warmWhite.opacity(0.94))
                                        .fixedSize(horizontal: false, vertical: true)
                                        .textSelection(.enabled)
                                    Spacer(minLength: 0)
                                }
                                .padding(.vertical, 10)

                                if idx < params.count - 1 {
                                    Rectangle()
                                        .fill(Color.white.opacity(0.08))
                                        .frame(height: 0.5)
                                }
                            }
                        }
                    }
                }
                .padding(.horizontal, 20)
                .padding(.vertical, 14)
            }
            .background(Color(red: 18 / 255, green: 17 / 255, blue: 16 / 255).ignoresSafeArea())
            .navigationTitle("创作参数")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("完成") { dismiss() }
                        .foregroundStyle(YinqiTheme.warmWhite)
                }
            }
        }
    }
}
