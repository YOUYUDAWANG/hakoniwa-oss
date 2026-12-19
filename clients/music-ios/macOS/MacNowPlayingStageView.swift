import CoreImage
import SwiftUI

struct MacNowPlayingStageView: View {
    @Bindable var store: YinqiStore
    @Bindable var desktop: MacDesktopController
    let song: Song
    var coverNamespace: Namespace.ID? = nil
    let onNavigate: (MacDetailRoute) -> Void
    var onOpenGallery: (() -> Void)? = nil
    let onClose: () -> Void

    @Environment(\.accessibilityReduceTransparency) private var reduceTransparency
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var showsLyricsPicker = false
    @State private var volume: Double = 1.0

    private var footerSourceLabel: String {
        if let label = song.displaySourceLabel, !label.isEmpty {
            return label
        }
        var parts: [String] = []
        if let suffix = song.suffix, !suffix.isEmpty {
            parts.append(suffix.uppercased())
        }
        if let br = song.bitRate, br > 0 {
            parts.append("\(br) kbps")
        }
        return parts.isEmpty ? "曲库" : parts.joined(separator: " · ")
    }

    var body: some View {
        GeometryReader { g in
            let lyricsVisible = desktop.showStagePanel && desktop.stagePanel == "歌词"
            let room = min(1, max(0, (g.size.width - 980) / 200))
            let margin = lyricsVisible ? max(g.size.width * (0.068 + room * 0.020), (g.size.width - 1180) / 2) : g.size.width * 0.066
            let gap = min(132, g.size.width * (lyricsVisible ? 0.078 + room * 0.016 : 0.087))
            let size = min(desktop.showStagePanel ? g.size.width * 0.368 : 420, g.size.height * (lyricsVisible ? 0.49 : 0.445), 480)

            let isArtStage = desktop.stagePanel == "曲绘" && desktop.showStagePanel

            ZStack {
                if isArtStage {
                    Color(red: 14 / 255, green: 14 / 255, blue: 15 / 255)
                        .ignoresSafeArea()
                } else {
                    AmbientCoverBackdrop(
                        artwork: store.player.backdropArtwork ?? store.player.artwork,
                        palette: store.player.artworkPalette,
                        moving: store.player.wantsPlayback && !reduceMotion,
                        showArtwork: !reduceTransparency,
                        saturation: 0.85,
                        dimTop: 0.26,
                        dimMiddle: 0.30,
                        dimBottom: 0.36
                    )
                    .frame(width: g.size.width, height: g.size.height)
                    .clipped()
                    .allowsHitTesting(false)
                }

                if isArtStage {
                    MacArtStage(
                        store: store,
                        desktop: desktop,
                        song: song,
                        onNavigate: onNavigate,
                        onOpenGallery: onOpenGallery,
                        onReturnToLibrary: onClose
                    )
                } else {
                    HStack(spacing: gap) {
                        if !desktop.showStagePanel { Spacer(minLength: 0) }
                        playerLeft(size: size)
                        if desktop.showStagePanel {
                            Group {
                                if desktop.stagePanel == "队列" {
                                    MacQueueListBody(store: store, onNavigate: onNavigate, onDark: true)
                                        .padding(.vertical, 72)
                                } else {
                                    MacApprovedLyricsView(
                                        store: store,
                                        song: song,
                                        onOpenCandidates: { showsLyricsPicker = true }
                                    )
                                    .id(song.id)
                                }
                            }
                            .frame(maxWidth: .infinity, maxHeight: .infinity)
                            .transition(.opacity)
                        } else {
                            Spacer(minLength: 0)
                        }
                    }
                    .padding(.horizontal, margin)
                    .frame(width: g.size.width, height: g.size.height)
                }

                // 顶部透明窗口拖拽条：仅非画室曲绘态铺满顶栏；画室曲绘态由 MacArtStage.topWhisperBar 中央空白处内嵌拖拽条，绝不挡顶栏按钮或 Quick Look 关闭钮
                if !(desktop.stagePanel == "曲绘" && desktop.showStagePanel) {
                    VStack(spacing: 0) {
                        MacWindowDragStrip()
                            .frame(maxWidth: .infinity)
                            .frame(height: 44)
                        Spacer(minLength: 0)
                    }
                }

                if desktop.optionsOpen || desktop.lyricOptionsOpen {
                    Color.clear.contentShape(Rectangle()).onTapGesture {
                        desktop.optionsOpen = false
                        desktop.lyricOptionsOpen = false
                    }
                }

                // 唯一统一「歌曲与舞台选项」入口 + 模式切换，共享右下角 Liquid Glass 胶囊（画室曲绘态由 MacArtStage 独管底部唱机舱，彻底消除重复胶囊与双「…」冲突）
                if !(desktop.stagePanel == "曲绘" && desktop.showStagePanel) {
                    VStack {
                        Spacer()
                        HStack {
                            Spacer()
                            VStack(alignment: .trailing, spacing: 8) {
                                if desktop.optionsOpen { optionsPopover }
                                HStack(spacing: 0) {
                                    Button {
                                        desktop.lyricOptionsOpen = false
                                        volume = Double(store.player.userVolume)
                                        desktop.optionsOpen.toggle()
                                    } label: {
                                        Image(systemName: "ellipsis")
                                            .font(.system(size: 15))
                                            .frame(width: 34, height: 34)
                                            .contentShape(Rectangle())
                                    }
                                    .buttonStyle(.plain)
                                    .accessibilityLabel("歌曲与舞台选项")
                                    .help("歌曲与舞台选项")

                                    panelButton("曲绘", icon: "photo.artframe")
                                    panelButton("歌词", icon: "quote.bubble")
                                    panelButton("队列", icon: "list.bullet")
                                }
                                .macLiquidGlass(in: Capsule(), interactive: true)
                            }
                        }
                        .padding(.trailing, 14)
                        .padding(.bottom, 12)
                    }
                    .opacity(desktop.artControlsHidden && !desktop.optionsOpen ? 0 : 1)
                }
            }
            .clipped()
        }
        .ignoresSafeArea()
        .environment(\.colorScheme, .dark)
        .foregroundStyle(.white)
        .tint(.white.opacity(0.85))
        .animation(reduceMotion ? nil : .smooth(duration: 0.28), value: desktop.showStagePanel)
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.18), value: desktop.stagePanel)
        .onAppear {
            volume = Double(store.player.userVolume)
            store.ensureLyricsLoaded(for: song)
            if desktop.stagePanel == "曲绘" { store.ensureSongArtLoaded(for: song) }
        }
        .onChange(of: desktop.stagePanel) { desktop.lyricOptionsOpen = false }
        .onChange(of: desktop.showStagePanel) { desktop.lyricOptionsOpen = false }
        .onChange(of: song.id) { _, _ in
            desktop.lyricOptionsOpen = false
            store.ensureLyricsLoaded(for: song)
            if desktop.stagePanel == "曲绘" { store.ensureSongArtLoaded(for: song) }
        }
        .sheet(isPresented: $showsLyricsPicker) {
            MacLyricsCandidateSheet(store: store, song: song)
                .frame(width: 460, height: 500)
        }
    }

    private func panelButton(_ panel: String, icon: String) -> some View {
        let active = desktop.showStagePanel && desktop.stagePanel == panel
        let shortcutHint: String = {
            switch panel {
            case "歌词": desktop.shortcuts.hintSuffix(for: .musicLyrics)
            case "队列": desktop.shortcuts.hintSuffix(for: .musicQueue)
            default: ""
            }
        }()
        return Button {
            desktop.optionsOpen = false
            desktop.lyricOptionsOpen = false
            if desktop.stagePanel == panel {
                desktop.showStagePanel.toggle()
            } else {
                desktop.stagePanel = panel
                desktop.showStagePanel = true
                if panel == "曲绘" { store.ensureSongArtLoaded(for: song) }
                if panel == "歌词" { store.ensureLyricsLoaded(for: song) }
            }
        } label: {
            Image(systemName: icon)
                .font(.system(size: 14.5))
                .frame(width: 34, height: 34)
                .contentShape(Rectangle())
                .background(.white.opacity(active ? 0.16 : 0), in: Capsule())
        }
        .buttonStyle(.plain)
        .help((active ? "隐藏" : "显示") + panel + shortcutHint)
    }

    @ViewBuilder
    private func stageHeroCover(size: CGFloat, isPlaying: Bool) -> some View {
        let glowColor = store.player.artworkPalette.accentTint
        let base = CoverView(
            coverID: song.resolvedCoverID,
            pipeline: store.library.imagePipeline,
            http: store.library.http,
            size: size,
            cornerRadius: 14,
            requestPixelSize: 640
        )
        .overlay(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .strokeBorder(
                    LinearGradient(
                        colors: [.white.opacity(0.24), .white.opacity(0.05)],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    ),
                    lineWidth: 0.7
                )
                .allowsHitTesting(false)
        )
        .shadow(
            color: glowColor.opacity(isPlaying ? 0.48 : 0.24),
            radius: isPlaying ? 38 : 18,
            x: 0,
            y: isPlaying ? 18 : 8
        )
        .shadow(
            color: .black.opacity(isPlaying ? 0.36 : 0.22),
            radius: isPlaying ? 22 : 12,
            x: 0,
            y: isPlaying ? 12 : 6
        )

        if let ns = coverNamespace {
            base.matchedGeometryEffect(id: "yinqi-active-cover-\(song.id)", in: ns, isSource: desktop.showsStage)
        } else {
            base
        }
    }

    private func playerLeft(size: CGFloat) -> some View {
        let isPlaying = store.player.wantsPlayback
        return VStack(spacing: 0) {
            stageHeroCover(size: size, isPlaying: isPlaying)
                .scaleEffect(isPlaying ? 1.0 : 0.78)
                .animation(reduceMotion ? nil : .spring(duration: 0.55, bounce: 0.08), value: isPlaying)
                .frame(width: size, height: size)

            HStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(song.title)
                        .font(.system(size: 15.5, weight: .bold))
                        .lineLimit(1)

                    HStack(spacing: 0) {
                        if let artistID = song.artistId, !artistID.isEmpty, !song.isOnline {
                            Button { onNavigate(.artist(id: artistID)) } label: {
                                Text(song.artist)
                                    .lineLimit(1)
                            }
                            .buttonStyle(.plain)
                            .layoutPriority(1)
                            .help(song.artist)
                        } else if !song.artist.isEmpty {
                            Button {
                                macLookupArtist(named: song.artist, store: store, onNavigate: onNavigate)
                            } label: {
                                Text(song.artist)
                                    .lineLimit(1)
                            }
                            .buttonStyle(.plain)
                            .layoutPriority(1)
                            .help(song.artist)
                        } else {
                            Text(song.artist).lineLimit(1).layoutPriority(1)
                        }

                        if !song.album.isEmpty {
                            Text(" — ")
                            if let albumID = song.albumId, !albumID.isEmpty, !song.isOnline {
                                Button { onNavigate(.album(id: albumID)) } label: {
                                    Text(song.album)
                                        .lineLimit(1)
                                }
                                .buttonStyle(.plain)
                            } else if let onlineAlbumID = song.onlineAlbumId, !onlineAlbumID.isEmpty,
                                      let prov = song.provider, !prov.isEmpty {
                                let kind = prov.lowercased() == "youtube" ? "ytm-album" : "album"
                                Button {
                                    onNavigate(.onlineCollection(kind: kind, id: onlineAlbumID, title: song.album, provider: prov))
                                } label: {
                                    Text(song.album)
                                        .lineLimit(1)
                                }
                                .buttonStyle(.plain)
                            } else {
                                Text(song.album).lineLimit(1)
                            }
                        }
                    }
                    .font(.system(size: 13.5))
                    .foregroundStyle(.white.opacity(0.64))
                    .lineLimit(1)
                    .help([song.artist, song.album].filter { !$0.isEmpty }.joined(separator: " — "))
                }
                .frame(maxWidth: .infinity, alignment: .leading)

                Button {
                    store.toggleFavorite(song)
                } label: {
                    Image(systemName: store.isStarred(song) ? "heart.fill" : "heart")
                        .font(.system(size: 13.5))
                        .foregroundStyle(store.isStarred(song) ? YinqiTheme.amberOnDark : .white.opacity(0.88))
                        .frame(width: 28, height: 28)
                }
                .buttonStyle(.plain)
                .background(.white.opacity(0.10), in: Circle())
                .help(store.isStarred(song) ? "取消喜欢" : "喜欢")
            }
            .padding(.top, 19)
            .padding(.bottom, 10)

            VStack(spacing: 10) {
                MacPlaybackScrubber(store: store, compact: false, lightOnDark: true)

                HStack(spacing: 0) {
                    Button { store.player.toggleShuffle() } label: {
                        Image(systemName: "shuffle")
                            .font(.system(size: 15))
                            .opacity(store.player.shuffleEnabled ? 1 : 0.68)
                    }
                    .buttonStyle(MacTransportButtonStyle(selected: store.player.shuffleEnabled))
                    .help("随机播放")

                    Spacer(minLength: 0)

                    Button { store.player.previous() } label: {
                        Image(systemName: "backward.fill").font(.system(size: 24))
                    }
                    .buttonStyle(MacTransportButtonStyle())
                    .help("上一首")

                    Spacer(minLength: 0)

                    Button { store.player.toggle() } label: {
                        Image(systemName: store.player.wantsPlayback ? "pause.fill" : "play.fill")
                            .font(.system(size: 32))
                            .frame(width: 34, height: 34)
                    }
                    .buttonStyle(MacTransportButtonStyle())
                    .help("播放 / 暂停（空格）")

                    Spacer(minLength: 0)

                    Button { store.player.next() } label: {
                        Image(systemName: "forward.fill").font(.system(size: 24))
                    }
                    .buttonStyle(MacTransportButtonStyle())
                    .help("下一首")

                    Spacer(minLength: 0)

                    Button { store.player.cycleRepeatMode() } label: {
                        Image(systemName: store.player.repeatMode == .one ? "repeat.1" : "repeat")
                            .font(.system(size: 15))
                            .opacity(store.player.repeatMode == .off ? 0.68 : 1)
                    }
                    .buttonStyle(MacTransportButtonStyle(selected: store.player.repeatMode != .off))
                    .help("循环模式")
                }
            }
        }
        .frame(width: size)
        .offset(y: 6)
    }

    private var lyricOptions: some View {
        VStack(alignment: .leading, spacing: 5) {
            Toggle("显示译文", isOn: $store.showLyricTranslation).toggleStyle(.switch).controlSize(.small)
            Divider()
            lyricAction("摘录与分享歌词…") {
                NotificationCenter.default.post(name: .yinqiShowSongMemory, object: nil, userInfo: ["song": song])
            }
            lyricAction("查找 / 更换歌词…") { showsLyricsPicker = true }
            lyricAction("重新拉取歌词") { store.loadLyrics(for: song, force: true) }
            lyricAction(store.currentLyrics?.hidden == true ? "恢复歌词显示" : "标为纯音乐（隐藏歌词）") {
                store.setLyricsHidden(for: song, hidden: store.currentLyrics?.hidden != true)
            }
            Divider()
            HStack {
                Button("−0.25 秒") { store.adjustLyricOffset(deltaSeconds: -0.25) }.help("歌词提前")
                Spacer()
                Button("重置") { store.resetLyricOffset() }
                Spacer()
                Button("+0.25 秒") { store.adjustLyricOffset(deltaSeconds: 0.25) }.help("歌词延后")
            }.controlSize(.small)
        }
        .padding(15).frame(width: 240)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 16))
        .shadow(color: .black.opacity(0.18), radius: 14, y: 5)
    }

    private func lyricAction(_ title: String, action: @escaping () -> Void) -> some View {
        Button {
            desktop.lyricOptionsOpen = false
            action()
        } label: {
            Text(title).frame(maxWidth: .infinity, minHeight: 26, alignment: .leading).contentShape(Rectangle())
        }.buttonStyle(.plain)
    }

    private var optionsPopover: some View {
        let moment = store.momentKind(for: song)
        return VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 6) {
                Text("音量").font(.caption).foregroundStyle(.secondary)
                Slider(value: $volume, in: 0...1)
                    .onChange(of: volume) { _, val in
                        store.player.setUserVolume(Float(val))
                    }
            }

            Toggle("音量均衡", isOn: Binding(
                get: { store.player.replayGainEnabled },
                set: { enabled in
                    if enabled != store.player.replayGainEnabled {
                        store.toggleReplayGain()
                    }
                }
            ))
            .toggleStyle(.switch)
            .controlSize(.small)

            if !desktop.audioOutput.devices.isEmpty {
                Menu {
                    Button {
                        desktop.audioOutput.selectSystemDefaultOutput()
                    } label: {
                        Label("跟随系统默认", systemImage: desktop.audioOutput.isFollowingSystemDefault ? "checkmark" : "speaker.wave.2")
                    }
                    Divider()
                    ForEach(desktop.audioOutput.devices) { device in
                        let pinned = !desktop.audioOutput.isFollowingSystemDefault && desktop.audioOutput.isSelected(device)
                        Button {
                            _ = desktop.audioOutput.selectOutputDevice(device.id)
                        } label: {
                            Label(device.name, systemImage: pinned ? "checkmark" : device.symbolName)
                        }
                    }
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: desktop.audioOutput.currentDevice?.symbolName ?? "hifispeaker")
                            .font(.caption)
                            .foregroundStyle(.white.opacity(0.82))
                        Text(desktop.audioOutput.currentDevice?.name ?? "跟随系统默认")
                            .font(.caption)
                            .foregroundStyle(.white)
                            .lineLimit(1)
                        Spacer()
                        Image(systemName: "chevron.up.chevron.down")
                            .font(.caption2)
                            .foregroundStyle(.white.opacity(0.5))
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                    .background(Color.white.opacity(0.10), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                }
                .menuStyle(.borderlessButton)
            }

            Divider()

            // 歌曲动作统一收敛于此
            Menu {
                if let albumID = song.albumId, !albumID.isEmpty, !song.isOnline {
                    Button("前往专辑") { desktop.optionsOpen = false; onNavigate(.album(id: albumID)) }
                } else if let onlineAlbumID = song.onlineAlbumId, !onlineAlbumID.isEmpty,
                          let prov = song.provider, !prov.isEmpty {
                    let kind = prov.lowercased() == "youtube" ? "ytm-album" : "album"
                    Button("前往在线专辑") {
                        desktop.optionsOpen = false
                        onNavigate(.onlineCollection(kind: kind, id: onlineAlbumID, title: song.album, provider: prov))
                    }
                }
                if let artistID = song.artistId, !artistID.isEmpty, !song.isOnline {
                    Button("前往艺人") { desktop.optionsOpen = false; onNavigate(.artist(id: artistID)) }
                } else if !song.artist.isEmpty {
                    Button("前往艺人") { desktop.optionsOpen = false; macLookupArtist(named: song.artist, store: store, onNavigate: onNavigate) }
                }
                Divider()
                Button("从这首起相似电台") { desktop.optionsOpen = false; store.playSimilar(to: song) }
                Button(moment == .more ? "取消还想继续听" : "还想继续听") {
                    store.setSongMoment(song, kind: moment == .more ? .off : .more)
                }
                Button(moment == .cool ? "取消暂时听腻" : "暂时听腻了") {
                    store.setSongMoment(song, kind: moment == .cool ? .off : .cool)
                }
                Button("歌曲记忆与百科") { desktop.optionsOpen = false; store.infoSong = song }
                if song.isOnline && !song.isAlreadyInLibrary {
                    Button("加入曲库") { desktop.optionsOpen = false; store.ingestTrack(song) }
                }
                Menu("加入歌单") {
                    MacAddToPlaylistMenuItems(song: song, store: store)
                }
            } label: {
                HStack {
                    Label("这首歌", systemImage: "music.note")
                        .font(.system(size: 12.5, weight: .medium))
                    Spacer()
                    Image(systemName: "chevron.right")
                        .font(.caption2)
                        .foregroundStyle(.white.opacity(0.5))
                }
                .contentShape(Rectangle())
            }
            .menuStyle(.borderlessButton)

            Menu {
                Toggle("显示译文", isOn: $store.showLyricTranslation)
                Divider()
                Button("查找 / 更换歌词…") { desktop.optionsOpen = false; showsLyricsPicker = true }
                Button("重新拉取歌词") { desktop.optionsOpen = false; store.loadLyrics(for: song, force: true) }
                Button("摘录与分享歌词…") {
                    desktop.optionsOpen = false
                    NotificationCenter.default.post(name: .yinqiShowSongMemory, object: nil, userInfo: ["song": song])
                }
                Button(store.currentLyrics?.hidden == true ? "恢复歌词显示" : "标为纯音乐（隐藏歌词）") {
                    desktop.optionsOpen = false
                    store.setLyricsHidden(for: song, hidden: store.currentLyrics?.hidden != true)
                }
                Divider()
                Button("歌词提前 0.25 秒") { store.adjustLyricOffset(deltaSeconds: -0.25) }
                Button("重置歌词偏移") { store.resetLyricOffset() }
                Button("歌词延后 0.25 秒") { store.adjustLyricOffset(deltaSeconds: 0.25) }
            } label: {
                HStack {
                    Label("歌词与时间轴", systemImage: "quote.bubble")
                        .font(.system(size: 12.5, weight: .medium))
                    Spacer()
                    if abs(store.lyricOffsetSeconds) >= 0.01 {
                        Text(String(format: "%+.2fs", store.lyricOffsetSeconds))
                            .font(.caption2.monospacedDigit())
                            .foregroundStyle(.white.opacity(0.6))
                    }
                    Image(systemName: "chevron.right")
                        .font(.caption2)
                        .foregroundStyle(.white.opacity(0.5))
                }
                .contentShape(Rectangle())
            }
            .menuStyle(.borderlessButton)

            Divider()
            MacSleepTimerSection(store: store)
            Divider()
            Button("返回音乐库") {
                desktop.optionsOpen = false
                onClose()
            }
            .font(.system(size: 12.5, weight: .medium))
            .buttonStyle(.plain)
        }
        .padding(16)
        .frame(width: 248)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .shadow(color: .black.opacity(0.24), radius: 18, y: 6)
    }

}

private struct MacTransportButtonStyle: ButtonStyle {
    var selected = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    func makeBody(configuration: Configuration) -> some View {
        MacTransportButtonBody(label: configuration.label, pressed: configuration.isPressed, selected: selected, reduceMotion: reduceMotion)
    }
}

private struct MacTransportButtonBody<Label: View>: View {
    let label: Label
    let pressed: Bool
    let selected: Bool
    let reduceMotion: Bool
    @State private var hovered = false

    var body: some View {
        label
            .padding(9)
            .background(Color.white.opacity(pressed ? 0.16 : (hovered || selected ? 0.10 : 0)), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            .contentShape(Rectangle())
            .scaleEffect(pressed && !reduceMotion ? 0.94 : 1)
            .onHover { hovered = $0 }
            .animation(reduceMotion ? nil : .easeOut(duration: 0.15), value: pressed)
    }
}

/// Observe only wheel input over this stage; a scroll view would also move the singing rows.
struct MacLyricScrollInput: NSViewRepresentable {
    let onScroll: (CGFloat) -> Void

    final class Coordinator {
        var monitor: Any?
        var onScroll: ((CGFloat) -> Void)?
    }

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        let coordinator = context.coordinator
        coordinator.monitor = NSEvent.addLocalMonitorForEvents(matching: .scrollWheel) { [weak view, weak coordinator] event in
            let handled = MainActor.assumeIsolated {
                guard let view, let window = view.window, event.window === window,
                      window.attachedSheet == nil, !view.isHiddenOrHasHiddenAncestor,
                      view.bounds.contains(view.convert(event.locationInWindow, from: nil)),
                      event.scrollingDeltaY != 0, let onScroll = coordinator?.onScroll else { return false }
                onScroll(event.scrollingDeltaY * (event.hasPreciseScrollingDeltas ? 1 : 35))
                return true
            }
            return handled ? nil : event
        }
        return view
    }

    func updateNSView(_ view: NSView, context: Context) {
        context.coordinator.onScroll = onScroll
    }

    static func dismantleNSView(_ view: NSView, coordinator: Coordinator) {
        if let monitor = coordinator.monitor { NSEvent.removeMonitor(monitor) }
        coordinator.onScroll = nil
    }
}

private struct MacApprovedLyricsView: View {
    @Bindable var store: YinqiStore
    let song: Song
    let onOpenCandidates: () -> Void

    var body: some View {
        let items = store.currentLyricsSongID == song.id ? store.currentLyricItems : []

        VStack(alignment: .leading, spacing: 0) {
            Color.clear.frame(height: 62).allowsHitTesting(false)

            if !items.isEmpty {
                LyricsStage(store: store)
                    .background(MacNoWindowDragOverlay())
                    .padding(.bottom, 42)

                if abs(store.lyricOffsetSeconds) >= 0.01 {
                    Text("歌词偏移 \(String(format: "%+.2fs", store.lyricOffsetSeconds))")
                        .font(.system(size: 10).monospacedDigit())
                        .foregroundStyle(.white.opacity(0.36))
                        .padding(.horizontal, 12)
                        .padding(.bottom, 12)
                }
            } else {
                Color.clear.overlay(alignment: .bottomTrailing) {
                    if store.isLoadingLyrics {
                        ProgressView("正在查找歌词").labelsHidden().controlSize(.small)
                            .frame(width: 36, height: 36)
                    } else {
                        Button(action: onOpenCandidates) {
                            Image(systemName: "magnifyingglass")
                                .frame(width: 36, height: 36)
                                .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .foregroundStyle(.secondary)
                        .help("查找歌词")
                        .accessibilityLabel("查找歌词")
                    }
                }
                .padding(.bottom, 58)
            }
        }
    }
}

struct MacLyricsCandidateSheet: View {
    @Bindable var store: YinqiStore
    let song: Song
    @Environment(\.dismiss) private var dismiss

    @State private var candidates: [LyricCandidate] = []
    @State private var isLoading = true
    @State private var isApplying = false
    @State private var isCheckingVerdicts = false
    @State private var checkResult: LyricCandidateCheckResponse?

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("查找 / 更换歌词").font(.headline)
                    Text("\(song.title) · \(song.artist)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                Spacer()
                if !candidates.isEmpty {
                    Button {
                        Task { await runCandidateCheck() }
                    } label: {
                        HStack(spacing: 5) {
                            if isCheckingVerdicts {
                                ProgressView().controlSize(.mini)
                            }
                            Text(isCheckingVerdicts ? "核对中…" : (checkResult == nil ? "实测校对" : "重新校对"))
                        }
                    }
                    .disabled(isCheckingVerdicts || store.isDemoMode || !store.player.network.isOnline)
                }
                Button("关闭") { dismiss() }
                    .keyboardShortcut(.cancelAction)
            }
            .padding(16)

            Divider()

            if isLoading {
                ProgressView("正在搜索多源歌词候选…")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if candidates.isEmpty {
                ContentUnavailableView("未找到其他候选歌词", systemImage: "text.magnifyingglass")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                List(candidates) { item in
                    let isPicked = checkResult?.pick == item.id
                    let verdict = checkResult?.verdicts[item.id]
                    let isMismatch = verdict?.isMismatch == true

                    Button {
                        Task {
                            isApplying = true
                            let ok = await store.chooseLyricsCandidate(songID: song.id, candidateID: item.id)
                            isApplying = false
                            if ok { dismiss() }
                        }
                    } label: {
                        VStack(alignment: .leading, spacing: 4) {
                            HStack(spacing: 6) {
                                Text(item.title ?? song.title).font(.subheadline.weight(.semibold))
                                if let src = item.sourceName ?? item.source ?? item.from {
                                    Text(src)
                                        .font(.caption2)
                                        .foregroundStyle(.secondary)
                                        .padding(.horizontal, 6)
                                        .padding(.vertical, 1)
                                        .background(Color.primary.opacity(0.06), in: Capsule())
                                }
                                if item.hasTranslation == true {
                                    Text("含译文").font(.caption2).foregroundStyle(.secondary)
                                }
                                if isPicked {
                                    Text("推荐")
                                        .font(.caption2.weight(.semibold))
                                        .foregroundStyle(YinqiTheme.primaryButtonFg)
                                        .padding(.horizontal, 6)
                                        .padding(.vertical, 1)
                                        .background(YinqiTheme.primaryButtonBg, in: Capsule())
                                } else if let v = verdict, !v.name.isEmpty, isMismatch {
                                    Text(v.name)
                                        .font(.caption2)
                                        .foregroundStyle(.secondary)
                                }
                                if item.current == true {
                                    Spacer()
                                    Text("当前使用").font(.caption2.weight(.semibold)).foregroundStyle(YinqiTheme.primary)
                                }
                            }
                            if let artist = item.artist, !artist.isEmpty {
                                Text(artist).font(.caption).foregroundStyle(.secondary)
                            }
                            if let why = verdict?.why, !why.isEmpty {
                                Text(why)
                                    .font(.caption)
                                    .foregroundStyle(isPicked ? YinqiTheme.primary.opacity(0.82) : .secondary)
                                    .lineLimit(2)
                            }
                            if let preview = item.preview?.prefix(2), !preview.isEmpty {
                                Text(preview.joined(separator: " / "))
                                    .font(.caption2)
                                    .foregroundStyle(.tertiary)
                                    .lineLimit(2)
                            }
                        }
                        .opacity(isMismatch && item.current != true ? 0.52 : 1.0)
                        .padding(.vertical, 4)
                    }
                    .buttonStyle(.plain)
                    .disabled(isApplying)
                }
            }
        }
        .task {
            isLoading = true
            candidates = (try? await store.library.lyricCandidates(song.id, title: song.title, artist: song.artist)) ?? []
            isLoading = false
            if !candidates.isEmpty {
                await runCandidateCheck()
            }
        }
    }

    private func runCandidateCheck() async {
        guard !store.isDemoMode, store.library.signedIn, store.player.network.isOnline, !candidates.isEmpty else { return }
        isCheckingVerdicts = true
        defer { isCheckingVerdicts = false }
        if let res = try? await store.library.checkLyricCandidates(song.id, title: "", artist: ""),
           !Task.isCancelled, res.checked {
            checkResult = res
        }
    }
}


/// 睡眠定时区块：15/30/45/60 分钟、本曲结束、取消与停止时间显示。
/// 从选项气泡里抽出来，桌面端可独立渲染验收。
struct MacSleepTimerSection: View {
    @Bindable var store: YinqiStore

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("睡眠定时").font(.caption).foregroundStyle(.secondary)
            if store.player.sleepAfterCurrentTrack {
                HStack {
                    Text("本曲结束后停止")
                        .font(.caption)
                    Spacer()
                    Button("取消") { store.player.clearSleepTimer() }
                        .font(.caption.weight(.semibold))
                        .buttonStyle(.plain)
                        .foregroundStyle(.white.opacity(0.92))
                }
            } else if let until = store.player.sleepUntil {
                HStack {
                    Text(until, format: .dateTime.hour().minute())
                        .font(.caption.monospacedDigit())
                    Text("停止")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Button("取消") { store.player.clearSleepTimer() }
                        .font(.caption.weight(.semibold))
                        .buttonStyle(.plain)
                        .foregroundStyle(.white.opacity(0.92))
                }
            } else {
                HStack(spacing: 6) {
                    ForEach([15, 30, 45, 60], id: \.self) { minutes in
                        Button("\(minutes)") { store.player.setSleepTimer(minutes: minutes) }
                            .font(.caption.monospacedDigit())
                            .padding(.horizontal, 8)
                            .padding(.vertical, 4)
                            .background(Color.white.opacity(0.12), in: .capsule)
                            .buttonStyle(.plain)
                            .help("\(minutes) 分钟后停止播放")
                    }
                }
                Button("本曲结束后停止") { store.player.setSleepAfterCurrentTrack() }
                    .font(.caption)
                    .buttonStyle(.plain)
                    .foregroundStyle(.secondary)
            }
        }
    }
}
