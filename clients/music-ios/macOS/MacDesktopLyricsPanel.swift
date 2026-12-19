import AppKit
import SwiftUI

/// 桌面级无框悬浮歌词窗口控制器（NSPanel `.floating` + 全空间常驻 + 持久化开关/穿透锁/字号/透明度）。
@MainActor
@Observable
final class MacDesktopLyricsController {
    static let originXKey = "yinqi.desktopLyrics.originX"
    static let originYKey = "yinqi.desktopLyrics.originY"
    static let clickThroughKey = "yinqi.desktopLyrics.clickThroughLocked.v1"
    static let fontSizeKey = "yinqi.desktopLyrics.fontSize.v1"
    static let opacityKey = "yinqi.desktopLyrics.opacity.v1"

    static let minFontSize: Double = 14
    static let maxFontSize: Double = 36
    static let defaultFontSize: Double = 22
    static let minOpacity: Double = 0.35
    static let maxOpacity: Double = 1.0
    static let defaultOpacity: Double = 1.0

    @ObservationIgnored private let defaults: UserDefaults

    var isVisible = false
    var isClickThroughLocked: Bool {
        didSet {
            defaults.set(isClickThroughLocked, forKey: Self.clickThroughKey)
            panel?.ignoresMouseEvents = isClickThroughLocked
        }
    }
    var fontSize: Double {
        didSet {
            let clamped = Self.clampFontSize(fontSize)
            if clamped != fontSize {
                fontSize = clamped
                return
            }
            defaults.set(clamped, forKey: Self.fontSizeKey)
            updatePanelHeightIfNeeded()
        }
    }
    var opacity: Double {
        didSet {
            let clamped = Self.clampOpacity(opacity)
            if clamped != opacity {
                opacity = clamped
                return
            }
            defaults.set(clamped, forKey: Self.opacityKey)
        }
    }

    @ObservationIgnored private var panel: NSPanel?
    @ObservationIgnored private var moveObserver: NSObjectProtocol?
    @ObservationIgnored private var screenChangeObserver: NSObjectProtocol?

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        self.isClickThroughLocked = defaults.bool(forKey: Self.clickThroughKey)
        if let savedFont = defaults.object(forKey: Self.fontSizeKey) as? Double, savedFont.isFinite {
            self.fontSize = Self.clampFontSize(savedFont)
        } else {
            self.fontSize = Self.defaultFontSize
        }
        if let savedOpacity = defaults.object(forKey: Self.opacityKey) as? Double, savedOpacity.isFinite {
            self.opacity = Self.clampOpacity(savedOpacity)
        } else {
            self.opacity = Self.defaultOpacity
        }
    }

    static func clampFontSize(_ value: Double) -> Double {
        min(maxFontSize, max(minFontSize, value.isFinite ? value : defaultFontSize))
    }

    static func clampOpacity(_ value: Double) -> Double {
        min(maxOpacity, max(minOpacity, value.isFinite ? value : defaultOpacity))
    }

    private var desiredPanelSize: NSSize {
        let height = max(112, CGFloat(fontSize) * 3.8 + 42)
        return NSSize(width: 720, height: height)
    }

    func show(store: YinqiStore, onClose: @escaping @MainActor () -> Void) {
        if let existing = panel {
            existing.ignoresMouseEvents = isClickThroughLocked
            updatePanelHeightIfNeeded()
            existing.orderFrontRegardless()
            isVisible = true
            return
        }

        let size = desiredPanelSize
        let origin = resolvedInitialOrigin(size: size)
        let rect = NSRect(origin: origin, size: size)

        let hudPanel = NSPanel(
            contentRect: rect,
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        hudPanel.level = .floating
        hudPanel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        hudPanel.isOpaque = false
        hudPanel.backgroundColor = .clear
        hudPanel.hasShadow = false
        hudPanel.isMovableByWindowBackground = true
        hudPanel.hidesOnDeactivate = false
        hudPanel.ignoresMouseEvents = isClickThroughLocked
        hudPanel.titleVisibility = .hidden
        hudPanel.titlebarAppearsTransparent = true

        let hostingView = NSHostingView(
            rootView: MacDesktopLyricsHUDView(
                store: store,
                controller: self,
                onClose: onClose
            )
        )
        hostingView.wantsLayer = true
        hostingView.layer?.backgroundColor = NSColor.clear.cgColor
        hudPanel.contentView = hostingView

        let defaultsStore = defaults
        moveObserver = NotificationCenter.default.addObserver(
            forName: NSWindow.didMoveNotification,
            object: hudPanel,
            queue: .main
        ) { [weak hudPanel] _ in
            guard let frame = hudPanel?.frame else { return }
            defaultsStore.set(Double(frame.origin.x), forKey: Self.originXKey)
            defaultsStore.set(Double(frame.origin.y), forKey: Self.originYKey)
        }
        screenChangeObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.ensurePanelVisibleOnConnectedScreens()
            }
        }

        self.panel = hudPanel
        hudPanel.orderFrontRegardless()
        isVisible = true
    }

    func hide() {
        panel?.orderOut(nil)
        isVisible = false
    }

    func toggleClickThroughLock() {
        isClickThroughLocked.toggle()
    }

    func adjustFontSize(by delta: Double) {
        fontSize = Self.clampFontSize(fontSize + delta)
    }

    func resetAppearance() {
        fontSize = Self.defaultFontSize
        opacity = Self.defaultOpacity
    }

    private func updatePanelHeightIfNeeded() {
        guard let panel else { return }
        let target = desiredPanelSize
        var frame = panel.frame
        let dy = target.height - frame.height
        guard abs(dy) > 1 else { return }
        frame.origin.y -= dy / 2
        frame.size.height = target.height
        panel.setFrame(frame, display: true)
    }

    /// Resolves panel origin across all connected monitors: restores any saved coordinate that lies on
    /// an active screen (clamped neatly inside that screen), or safely recovers onto the primary screen
    /// if the previously used external monitor was disconnected.
    nonisolated static func resolveOrigin(
        savedOrigin: NSPoint?,
        panelSize: NSSize,
        screenVisibleFrames: [NSRect],
        primaryVisibleFrame: NSRect
    ) -> NSPoint {
        if let saved = savedOrigin, saved.x.isFinite, saved.y.isFinite {
            let savedRect = NSRect(origin: saved, size: panelSize)
            let savedCenter = NSPoint(x: savedRect.midX, y: savedRect.midY)
            if let matchingScreen = screenVisibleFrames.first(where: { $0.contains(savedCenter) })
                ?? screenVisibleFrames.first(where: { $0.intersects(savedRect) }) {
                let clampedX = min(max(saved.x, matchingScreen.minX), max(matchingScreen.minX, matchingScreen.maxX - panelSize.width))
                let clampedY = min(max(saved.y, matchingScreen.minY), max(matchingScreen.minY, matchingScreen.maxY - panelSize.height))
                return NSPoint(x: clampedX, y: clampedY)
            }
        }
        return NSPoint(
            x: primaryVisibleFrame.midX - panelSize.width / 2,
            y: primaryVisibleFrame.minY + 46
        )
    }

    private func ensurePanelVisibleOnConnectedScreens() {
        guard let panel else { return }
        let frames = NSScreen.screens.map(\.visibleFrame)
        guard let primary = (NSScreen.main ?? NSScreen.screens.first)?.visibleFrame else { return }
        let currentFrame = panel.frame
        let currentCenter = NSPoint(x: currentFrame.midX, y: currentFrame.midY)
        let onAnyScreen = frames.contains(where: { $0.contains(currentCenter) })
        if !onAnyScreen {
            let recovered = Self.resolveOrigin(
                savedOrigin: nil,
                panelSize: currentFrame.size,
                screenVisibleFrames: frames,
                primaryVisibleFrame: primary
            )
            panel.setFrameOrigin(recovered)
        }
    }

    private func resolvedInitialOrigin(size: NSSize) -> NSPoint {
        let frames = NSScreen.screens.map(\.visibleFrame)
        let primary = (NSScreen.main ?? NSScreen.screens.first)?.visibleFrame
            ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let saved: NSPoint? = {
            if let savedX = defaults.object(forKey: Self.originXKey) as? Double,
               let savedY = defaults.object(forKey: Self.originYKey) as? Double {
                return NSPoint(x: CGFloat(savedX), y: CGFloat(savedY))
            }
            return nil
        }()
        return Self.resolveOrigin(
            savedOrigin: saved,
            panelSize: size,
            screenVisibleFrames: frames.isEmpty ? [primary] : frames,
            primaryVisibleFrame: primary
        )
    }

    deinit {
        if let moveObserver {
            NotificationCenter.default.removeObserver(moveObserver)
        }
        if let screenChangeObserver {
            NotificationCenter.default.removeObserver(screenChangeObserver)
        }
    }
}

private struct MacDesktopLyricsHUDView: View {
    @Bindable var store: YinqiStore
    @Bindable var controller: MacDesktopLyricsController
    let onClose: () -> Void

    @State private var isHovered = false
    @State private var showsStyleControls = false

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 10.0, paused: !store.player.isPlaying)) { tick in
            let currentSong = store.player.current
            let secs = store.player.interpolatedPosition(at: tick.date)
            let activeItem = resolvedActiveItem(at: secs)
            let showChrome = (isHovered || showsStyleControls) && !controller.isClickThroughLocked

            ZStack(alignment: .topTrailing) {
                VStack(spacing: 4) {
                    if let item = activeItem,
                       case .line(let text, let translation, _, _, _) = item.kind {
                        primaryLineView(item, text: text)
                        if store.showLyricTranslation,
                           let trans = translation?.trimmingCharacters(in: .whitespacesAndNewlines),
                           !trans.isEmpty {
                            Text(trans)
                                .font(.system(size: max(11, CGFloat(controller.fontSize) * 0.62), weight: .medium))
                                .foregroundStyle(Color(red: 1.0, green: 0.985, blue: 0.96).opacity(0.84))
                                .lineLimit(1)
                                .shadow(color: .black.opacity(0.75), radius: 3.5, x: 0, y: 1.2)
                        }
                    } else if let song = currentSong {
                        Text("\(song.title) — \(song.artist)")
                            .font(.system(size: max(14, CGFloat(controller.fontSize) * 0.82), weight: .semibold, design: .rounded))
                            .foregroundStyle(Color(red: 1.0, green: 0.992, blue: 0.973).opacity(0.86))
                            .lineLimit(1)
                            .shadow(color: .black.opacity(0.75), radius: 4, x: 0, y: 1.5)
                    } else {
                        Text("Tone · 等待播放")
                            .font(.system(size: 15, weight: .medium))
                            .foregroundStyle(Color.white.opacity(0.68))
                            .shadow(color: .black.opacity(0.7), radius: 3, x: 0, y: 1)
                    }
                }
                .opacity(controller.opacity)
                .padding(.horizontal, 20)
                .padding(.vertical, 10)
                .background(
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .fill(Color.black.opacity(showChrome ? 0.54 : 0.36))
                )
                .overlay(
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .strokeBorder(Color.white.opacity(showChrome ? 0.18 : 0.10), lineWidth: 0.5)
                )
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .center)

                if showChrome {
                    VStack(alignment: .trailing, spacing: 6) {
                        HStack(spacing: 4) {
                            if let song = currentSong {
                                Button {
                                    store.toggleFavorite(song)
                                } label: {
                                    Image(systemName: store.isStarred(song) ? "heart.fill" : "heart")
                                        .font(.system(size: 11, weight: .semibold))
                                        .foregroundStyle(store.isStarred(song) ? YinqiTheme.amberOnDark : .white.opacity(0.88))
                                        .frame(width: 24, height: 24)
                                }
                                .buttonStyle(.plain)
                                .help(store.isStarred(song) ? "取消喜欢" : "喜欢")
                            }

                            Button {
                                store.player.toggle()
                            } label: {
                                Image(systemName: store.player.wantsPlayback ? "pause.fill" : "play.fill")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundStyle(.white.opacity(0.9))
                                    .frame(width: 24, height: 24)
                            }
                            .buttonStyle(.plain)
                            .help(store.player.wantsPlayback ? "暂停" : "播放")

                            Button {
                                withAnimation(.easeOut(duration: 0.14)) {
                                    showsStyleControls.toggle()
                                }
                            } label: {
                                Image(systemName: "textformat.size")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundStyle(showsStyleControls ? YinqiTheme.amberOnDark : .white.opacity(0.88))
                                    .frame(width: 24, height: 24)
                            }
                            .buttonStyle(.plain)
                            .help("字号与透明度")

                            Button {
                                showsStyleControls = false
                                controller.toggleClickThroughLock()
                            } label: {
                                Image(systemName: "lock.open")
                                    .font(.system(size: 10.5, weight: .semibold))
                                    .foregroundStyle(.white.opacity(0.88))
                                    .frame(width: 24, height: 24)
                            }
                            .buttonStyle(.plain)
                            .help("锁定点击穿透 (⌥⇧⌘L 解锁)")

                            Button(action: onClose) {
                                Image(systemName: "xmark")
                                    .font(.system(size: 10, weight: .bold))
                                    .foregroundStyle(.white.opacity(0.8))
                                    .frame(width: 24, height: 24)
                            }
                            .buttonStyle(.plain)
                            .help("隐藏桌面悬浮歌词 (⌥⌘L)")
                        }
                        .padding(.horizontal, 6)
                        .padding(.vertical, 3)
                        .background(.ultraThinMaterial, in: Capsule())

                        if showsStyleControls {
                            HStack(spacing: 10) {
                                HStack(spacing: 4) {
                                    Button {
                                        controller.adjustFontSize(by: -2)
                                    } label: {
                                        Image(systemName: "minus")
                                            .font(.system(size: 10, weight: .bold))
                                            .frame(width: 20, height: 20)
                                    }
                                    .buttonStyle(.plain)
                                    .disabled(controller.fontSize <= MacDesktopLyricsController.minFontSize)

                                    Text("\(Int(controller.fontSize.rounded()))pt")
                                        .font(.system(size: 10.5, weight: .medium).monospacedDigit())
                                        .frame(width: 30)

                                    Button {
                                        controller.adjustFontSize(by: 2)
                                    } label: {
                                        Image(systemName: "plus")
                                            .font(.system(size: 10, weight: .bold))
                                            .frame(width: 20, height: 20)
                                    }
                                    .buttonStyle(.plain)
                                    .disabled(controller.fontSize >= MacDesktopLyricsController.maxFontSize)
                                }

                                Divider().frame(height: 12)

                                HStack(spacing: 5) {
                                    Image(systemName: "circle.lefthalf.filled")
                                        .font(.system(size: 10))
                                        .foregroundStyle(.white.opacity(0.75))
                                    Slider(
                                        value: $controller.opacity,
                                        in: MacDesktopLyricsController.minOpacity...MacDesktopLyricsController.maxOpacity
                                    )
                                    .controlSize(.mini)
                                    .frame(width: 72)
                                    Text("\(Int((controller.opacity * 100).rounded()))%")
                                        .font(.system(size: 10).monospacedDigit())
                                        .foregroundStyle(.white.opacity(0.75))
                                        .frame(width: 30, alignment: .trailing)
                                }

                                Button("重置") {
                                    controller.resetAppearance()
                                }
                                .font(.system(size: 10, weight: .medium))
                                .foregroundStyle(.white.opacity(0.78))
                                .buttonStyle(.plain)
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 5)
                            .background(.ultraThinMaterial, in: Capsule())
                            .transition(.opacity.combined(with: .move(edge: .top)))
                        }
                    }
                    .padding(.top, 8)
                    .padding(.trailing, 10)
                    .transition(.opacity)
                }
            }
        }
        .onHover { hovering in
            withAnimation(.easeOut(duration: 0.14)) {
                isHovered = hovering
                if !hovering {
                    showsStyleControls = false
                }
            }
        }
        .onChange(of: controller.isClickThroughLocked) { _, locked in
            if locked {
                showsStyleControls = false
                isHovered = false
            }
        }
        .environment(\.colorScheme, .dark)
    }

    @ViewBuilder
    private func primaryLineView(_ item: LyricDisplayItem, text: String) -> some View {
        let baseColor = Color(red: 1.0, green: 0.992, blue: 0.973)
        let size = CGFloat(controller.fontSize)
        if item.hasRuby {
            RubyLyricFlowView(
                segments: item.rubySegments,
                font: .system(size: size, weight: .semibold, design: .rounded),
                fontSize: size,
                tracking: 0.2,
                alignment: .center,
                color: baseColor,
                rubyColor: baseColor.opacity(0.76)
            )
            .shadow(color: .black.opacity(0.78), radius: 4.5, x: 0, y: 1.5)
        } else {
            Text(text)
                .font(.system(size: size, weight: .semibold, design: .rounded))
                .foregroundStyle(baseColor)
                .multilineTextAlignment(.center)
                .lineLimit(2)
                .shadow(color: .black.opacity(0.78), radius: 4.5, x: 0, y: 1.5)
        }
    }

    private func resolvedActiveItem(at seconds: Double) -> LyricDisplayItem? {
        guard store.currentLyricsSongID == store.player.current?.id else { return nil }
        let items = store.currentLyricItems
        guard !items.isEmpty,
              let idx = LyricModel.activeIndex(in: items, atSeconds: seconds, offsetSeconds: store.lyricOffsetSeconds),
              items.indices.contains(idx) else { return nil }
        let item = items[idx]
        guard item.isPlayableLine else { return nil }
        return item
    }
}
