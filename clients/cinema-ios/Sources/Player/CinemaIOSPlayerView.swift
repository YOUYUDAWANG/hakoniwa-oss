import AVKit
import SwiftUI
import UIKit

enum CinemaIOSInspectorTab: String, CaseIterable {
    case episodes = "选集"
    case audio = "音轨"
    case subtitles = "字幕"
    case danmaku = "弹幕"
    case settings = "播放"
}

struct CinemaIOSPlayerView: View {
    @Environment(CinemaStore.self) private var store
    @Environment(\.scenePhase) private var scenePhase
    @Bindable var coordinator: CinemaIOSPlaybackCoordinator
    @State private var showControls = true
    @State private var isScreenLocked = false
    @State private var isHoldBoosting = false
    @GestureState private var isPressingHold = false
    @State private var dragScrubPos: Double?
    @State private var activeDrawer: CinemaIOSInspectorTab?
    @State private var gestureHUD: (symbol: String, text: String, progress: Double?)?
    @State private var hideControlsTask: Task<Void, Never>?
    @State private var pendingSingleTapTask: Task<Void, Never>?
    @State private var lastTapAt: Date = .distantPast
    @State private var lastTapLocation: CGPoint = .zero
    @State private var videoCacheBytes: Int64?
    @State private var clearingVideoCache = false
    @State private var showSubTiming = false
    @State private var showDanmakuOffset = false
    @State private var showAdvancedTools = false
    @State private var gestureMachine = CinemaTouchGestureStateMachine()
    @State private var containerSize: CGSize = .zero

    var body: some View {
        GeometryReader { geo in
            ZStack {
                Color.black.ignoresSafeArea()

                // 画面贴满容器，控件显隐绝不改变视频尺寸
                MPVVideoRepresentable(videoView: coordinator.videoView)
                    .ignoresSafeArea()

                DanmakuRepresentable(danmakuView: coordinator.danmakuView)
                    .ignoresSafeArea()
                    .allowsHitTesting(false)

                // 全屏触控手势层（左滑亮度 / 右滑音量 / 横滑进度 / 单双击 / 长按 2.5× / 捏合铺满）
                touchLayer(size: geo.size)

                // 锁屏后仅在轻点时露出一枚解锁按钮
                if isScreenLocked {
                    if showControls {
                        HStack {
                            Button {
                                isScreenLocked = false
                                revealControls()
                            } label: {
                                Image(systemName: "lock.fill")
                                    .font(.system(size: 16, weight: .semibold))
                                    .foregroundStyle(.white)
                                    .frame(width: 44, height: 44)
                                    .cinemaGlassCapsule(interactive: true)
                            }
                            .padding(.leading, 24)
                            Spacer()
                        }
                    }
                } else {
                    if showControls {
                        controlsOverlay(geo: geo)
                            .transition(.opacity.animation(.easeOut(duration: 0.16)))
                    }

                    // 常驻码率/网速浮层（即使控制栏自动收起也可实时观看，点击隐藏）
                    if coordinator.showStatsOverlay && !coordinator.detailedStatsText.isEmpty {
                        VStack {
                            HStack {
                                Button {
                                    coordinator.showStatsOverlay = false
                                } label: {
                                    Text(coordinator.detailedStatsText)
                                        .font(.system(size: 11, design: .monospaced))
                                        .foregroundStyle(.white.opacity(0.92))
                                        .multilineTextAlignment(.leading)
                                        .padding(.horizontal, 12)
                                        .padding(.vertical, 9)
                                        .cinemaGlassCard(cornerRadius: 12)
                                }
                                .buttonStyle(.plain)
                                .padding(.leading, 16)
                                .padding(.top, showControls ? 74 : 20)
                                Spacer()
                            }
                            Spacer()
                        }
                    }

                    // 跳过片头浮钮
                    if coordinator.showSkipIntro && activeDrawer == nil {
                        VStack {
                            Spacer()
                            HStack {
                                Spacer()
                                Button {
                                    coordinator.skipIntro()
                                } label: {
                                    Label("跳过片头", systemImage: "forward.frame.fill")
                                        .font(.system(size: 13.5, weight: .semibold))
                                        .foregroundStyle(.black)
                                        .padding(.horizontal, 16)
                                        .frame(height: 36)
                                        .background(CinemaIOSTheme.amberGlow, in: Capsule())
                                }
                                .padding(.trailing, 20)
                                .padding(.bottom, showControls ? 116 : 28)
                            }
                        }
                    }

                    // 片尾曲轻柔跳过浮卡（不强行倒计时切走，方便听 ED 或随时一点切集）
                    if coordinator.showEDSkip && coordinator.nextUpCountdown == nil && activeDrawer == nil {
                        VStack {
                            Spacer()
                            HStack {
                                Spacer()
                                HStack(spacing: 12) {
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text("片尾曲进行中")
                                            .font(.system(size: 11.5, weight: .semibold))
                                            .foregroundStyle(CinemaIOSTheme.amberGlow)
                                        Text(coordinator.nextUpLabel.isEmpty ? "下一集" : coordinator.nextUpLabel)
                                            .font(.system(size: 13.5, weight: .semibold))
                                            .foregroundStyle(.white)
                                            .lineLimit(1)
                                    }
                                    Button("跳过片尾") { coordinator.playNext() }
                                        .font(.system(size: 13, weight: .semibold))
                                        .foregroundStyle(.black)
                                        .padding(.horizontal, 12)
                                        .frame(height: 30)
                                        .background(CinemaIOSTheme.amberGlow, in: Capsule())
                                    Button {
                                        coordinator.cancelNextUp()
                                    } label: {
                                        Image(systemName: "xmark")
                                            .font(.system(size: 12, weight: .semibold))
                                            .foregroundStyle(.white.opacity(0.75))
                                            .frame(width: 28, height: 28)
                                    }
                                }
                                .padding(.horizontal, 14)
                                .padding(.vertical, 10)
                                .cinemaGlassCard(cornerRadius: 16)
                                .padding(.trailing, 20)
                                .padding(.bottom, showControls ? 116 : 28)
                            }
                        }
                    }

                    // 片尾下一集自动连播卡片
                    if let countdown = coordinator.nextUpCountdown, activeDrawer == nil {
                        VStack {
                            Spacer()
                            HStack {
                                Spacer()
                                HStack(spacing: 12) {
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text("\(countdown) 秒后播放下一集")
                                            .font(.system(size: 11.5, weight: .semibold))
                                            .foregroundStyle(CinemaIOSTheme.amberGlow)
                                        Text(coordinator.nextUpLabel.isEmpty ? "下一集" : coordinator.nextUpLabel)
                                            .font(.system(size: 13.5, weight: .semibold))
                                            .foregroundStyle(.white)
                                            .lineLimit(1)
                                    }
                                    Button("立即播") { coordinator.playNext() }
                                        .font(.system(size: 13, weight: .semibold))
                                        .foregroundStyle(.black)
                                        .padding(.horizontal, 12)
                                        .frame(height: 30)
                                        .background(CinemaIOSTheme.amberGlow, in: Capsule())
                                    Button {
                                        coordinator.cancelNextUp()
                                    } label: {
                                        Image(systemName: "xmark")
                                            .font(.system(size: 12, weight: .semibold))
                                            .foregroundStyle(.white.opacity(0.75))
                                            .frame(width: 28, height: 28)
                                    }
                                }
                                .padding(.horizontal, 14)
                                .padding(.vertical, 10)
                                .cinemaGlassCard(cornerRadius: 16)
                                .padding(.trailing, 20)
                                .padding(.bottom, showControls ? 116 : 28)
                            }
                        }
                    }
                }

                // 长按 2.5× 顶徽章
                if isHoldBoosting {
                    VStack {
                        Label("2.5× 倍速快进中", systemImage: "forward.fill")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 14)
                            .frame(height: 32)
                            .cinemaGlassCapsule()
                            .padding(.top, 56)
                        Spacer()
                    }
                    .allowsHitTesting(false)
                }

                // 缓冲指示
                if coordinator.isBuffering && coordinator.errorMessage == nil {
                    VStack(spacing: 8) {
                        ProgressView().tint(.white).scaleEffect(1.1)
                        if !coordinator.bufferStatusText.isEmpty {
                            Text(coordinator.bufferStatusText)
                                .font(.system(size: 12, weight: .medium, design: .monospaced))
                                .foregroundStyle(.white.opacity(0.85))
                        }
                    }
                    .allowsHitTesting(false)
                }

                // 手势 / 动作中央 HUD
                if let hud = gestureHUD {
                    VStack(spacing: 8) {
                        Image(systemName: hud.symbol)
                            .font(.system(size: 22, weight: .semibold))
                            .foregroundStyle(.white)
                        Text(hud.text)
                            .font(.system(size: 13, weight: .semibold, design: .monospaced))
                            .foregroundStyle(.white)
                        if let prog = hud.progress {
                            CinemaIOSProgressBar(percent: prog * 100, height: 4)
                                .frame(width: 112)
                        }
                    }
                    .padding(.horizontal, 18)
                    .padding(.vertical, 14)
                    .cinemaGlassCard(cornerRadius: 16)
                    .allowsHitTesting(false)
                } else if let text = coordinator.hudText, let sym = coordinator.hudSymbol {
                    VStack {
                        Label(text, systemImage: sym)
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 14)
                            .frame(height: 34)
                            .cinemaGlassCapsule()
                            .padding(.top, 56)
                        Spacer()
                    }
                    .allowsHitTesting(false)
                }

                // 播放错误 / 切集失败卡片
                if let err = coordinator.errorMessage ?? coordinator.switchFailedMessage {
                    VStack(spacing: 12) {
                        Text(err)
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(.white)
                            .multilineTextAlignment(.center)
                        HStack(spacing: 10) {
                            Button("重试") {
                                if coordinator.switchFailedMessage != nil {
                                    coordinator.retryPendingSwitch()
                                } else {
                                    coordinator.retryCurrentStream()
                                }
                            }
                            .font(.system(size: 13.5, weight: .semibold))
                            .foregroundStyle(Color.black.opacity(0.92))
                            .padding(.horizontal, 16)
                            .frame(height: 34)
                            .background(CinemaIOSTheme.primary, in: Capsule())

                            Button("关闭") { coordinator.closeIfOpen() }
                                .font(.system(size: 13.5, weight: .medium))
                                .foregroundStyle(.white)
                                .padding(.horizontal, 16)
                                .frame(height: 34)
                                .cinemaGlassCapsule(interactive: true)
                        }
                    }
                    .padding(20)
                    .frame(maxWidth: 340)
                    .cinemaGlassCard(cornerRadius: 18)
                }

                // 右侧滑出控制抽屉（选集 / 字幕 / 音轨 / 弹幕 / 画面）
                if let drawer = activeDrawer {
                    HStack(spacing: 0) {
                        Color.black.opacity(0.01)
                            .contentShape(Rectangle())
                            .onTapGesture {
                                withAnimation(.snappy(duration: 0.2)) { activeDrawer = nil }
                            }
                        inspectorDrawer(drawer)
                            .frame(width: min(330, geo.size.width * 0.78))
                            .transition(.move(edge: .trailing))
                    }
                }
            }
            .onAppear {
                containerSize = geo.size
                coordinator.onWillResignActive = { cancelHoldSpeed() }
                coordinator.updateSubtitleClearance(controlsVisible: showControls, containerHeight: geo.size.height)
                scheduleAutoHide()
            }
            .onDisappear {
                pendingSingleTapTask?.cancel()
                pendingSingleTapTask = nil
                hideControlsTask?.cancel()
                cancelHoldSpeed()
                coordinator.onWillResignActive = nil
            }
            .onChange(of: geo.size) { _, newSize in
                containerSize = newSize
                coordinator.updateSubtitleClearance(controlsVisible: showControls, containerHeight: newSize.height)
            }
            .onChange(of: showControls) { _, visible in
                coordinator.updateSubtitleClearance(controlsVisible: visible, containerHeight: containerSize.height)
            }
            .onChange(of: scenePhase) { _, phase in
                if phase != .active {
                    cancelHoldSpeed()
                }
            }
            .onChange(of: isPressingHold) { _, pressing in
                if !pressing {
                    cancelHoldSpeed()
                }
            }
            .onChange(of: isScreenLocked) { _, locked in
                if locked { cancelHoldSpeed() }
            }
            .onChange(of: activeDrawer) { _, tab in
                if tab != nil { cancelHoldSpeed() }
                if tab == .settings {
                    Task {
                        videoCacheBytes = await CinemaDiskCache.shared.currentBytesAsync()
                    }
                }
            }
            .onReceive(NotificationCenter.default.publisher(for: UIApplication.willResignActiveNotification)) { _ in
                cancelHoldSpeed()
            }
        }
        .statusBarHidden(!showControls)
        .persistentSystemOverlays(.hidden)
        .sheet(isPresented: Bindable(store).showNijikaDrawer) {
            CinemaIOSNijikaSheet()
                .environment(store)
                .presentationDetents([.medium, .large])
                .presentationDragIndicator(.visible)
        }
    }

    private func touchLayer(size: CGSize) -> some View {
        Color.clear
            .contentShape(Rectangle())
            .gesture(
                SpatialTapGesture(count: 1)
                    .onEnded { value in
                        handleVideoTap(at: value.location, size: size)
                    }
            )
            .simultaneousGesture(
                DragGesture(minimumDistance: 8)
                    .onChanged { value in
                        pendingSingleTapTask?.cancel()
                        pendingSingleTapTask = nil
                        guard !isScreenLocked, activeDrawer == nil, !isHoldBoosting, gestureMachine.axis != .longPressBoost else { return }
                        if gestureMachine.axis == .none {
                            gestureMachine.begin(
                                at: value.startLocation,
                                viewport: size,
                                brightness: coordinator.deviceControls.currentBrightness(),
                                volume: coordinator.deviceControls.currentVolume(),
                                position: coordinator.position,
                                duration: coordinator.duration
                            )
                        }
                        switch gestureMachine.update(to: value.location, viewport: size) {
                        case .none:
                            break
                        case let .brightness(b):
                            coordinator.deviceControls.setBrightness(b)
                            gestureHUD = ("sun.max.fill", "\(Int(round(b * 100)))%", Double(b))
                        case let .volume(v):
                            coordinator.deviceControls.setVolume(v)
                            gestureHUD = (v < 0.01 ? "speaker.slash.fill" : "speaker.wave.2.fill", "\(Int(round(v * 100)))%", Double(v))
                        case let .seek(target, delta):
                            dragScrubPos = target
                            let sign = delta >= 0 ? "+" : ""
                            gestureHUD = (delta >= 0 ? "goforward" : "gobackward", "\(cinemaFmtTime(target)) (\(sign)\(Int(delta))s)", nil)
                        }
                    }
                    .onEnded { _ in
                        guard !isHoldBoosting, gestureMachine.axis != .longPressBoost else { return }
                        if let target = dragScrubPos {
                            dragScrubPos = nil
                            coordinator.seekAbsolute(target, exact: false)
                        }
                        gestureMachine.resetDrag()
                        gestureHUD = nil
                    }
            )
            .simultaneousGesture(
                LongPressGesture(minimumDuration: 0.35)
                    .sequenced(before: DragGesture(minimumDistance: 0))
                    .updating($isPressingHold) { value, state, _ in
                        if case .second(true, _) = value {
                            state = true
                        }
                    }
                    .onChanged { value in
                        guard !isScreenLocked, activeDrawer == nil else { return }
                        if case .second(true, _) = value, !isHoldBoosting {
                            pendingSingleTapTask?.cancel()
                            pendingSingleTapTask = nil
                            if gestureMachine.beginLongPressBoost() {
                                isHoldBoosting = true
                                dragScrubPos = nil
                                gestureHUD = nil
                                coordinator.setTemporaryHoldSpeed(2.5)
                            }
                        }
                    }
                    .onEnded { _ in
                        cancelHoldSpeed()
                    }
            )
            .simultaneousGesture(
                MagnifyGesture()
                    .onEnded { value in
                        guard !isScreenLocked else { return }
                        if value.magnification > 1.15 && !coordinator.aspectFill {
                            coordinator.toggleAspectFill()
                        } else if value.magnification < 0.88 && coordinator.aspectFill {
                            coordinator.toggleAspectFill()
                        }
                    }
            )
    }

    /// 紧凑 185ms 双击并轨：锁屏状态 0ms 瞬显解锁钮，普通单击比 SwiftUI 默认 exclusively(before:) 快近一倍且保留双击快进/暂停。
    private func handleVideoTap(at point: CGPoint, size: CGSize) {
        if isScreenLocked {
            pendingSingleTapTask?.cancel()
            pendingSingleTapTask = nil
            withAnimation(.easeOut(duration: 0.14)) {
                showControls.toggle()
            }
            if showControls { scheduleAutoHide() }
            return
        }

        let now = Date()
        let dt = now.timeIntervalSince(lastTapAt)
        let dist = hypot(point.x - lastTapLocation.x, point.y - lastTapLocation.y)
        if dt <= 0.22 && dist <= 68 {
            pendingSingleTapTask?.cancel()
            pendingSingleTapTask = nil
            lastTapAt = .distantPast
            if point.x < size.width * 0.30 {
                coordinator.jump(-10)
            } else if point.x > size.width * 0.70 {
                coordinator.jump(10)
            } else {
                coordinator.togglePause()
            }
            return
        }

        lastTapAt = now
        lastTapLocation = point
        pendingSingleTapTask?.cancel()
        pendingSingleTapTask = Task {
            try? await Task.sleep(for: .milliseconds(185))
            guard !Task.isCancelled else { return }
            withAnimation(.easeOut(duration: 0.15)) {
                showControls.toggle()
            }
            if showControls { scheduleAutoHide() }
        }
    }

    private func cancelHoldSpeed() {
        guard isHoldBoosting || gestureMachine.axis == .longPressBoost else { return }
        isHoldBoosting = false
        gestureMachine.endLongPressBoost()
        coordinator.setTemporaryHoldSpeed(nil)
    }

    private func controlsOverlay(geo: GeometryProxy) -> some View {
        VStack(spacing: 0) {
            // 顶部控制条
            HStack(spacing: 12) {
                Button {
                    coordinator.closeIfOpen()
                } label: {
                    Image(systemName: "chevron.left")
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(.white)
                        .frame(width: 38, height: 38)
                        .cinemaGlassCapsule(interactive: true)
                }

                VStack(alignment: .leading, spacing: 1) {
                    if !coordinator.seriesName.isEmpty {
                        Text(coordinator.seriesName)
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(.white.opacity(0.65))
                            .lineLimit(1)
                    }
                    Text(coordinator.displayTitle)
                        .font(.system(size: 14.5, weight: .semibold))
                        .foregroundStyle(.white)
                        .lineLimit(1)
                    if !coordinator.liveTelemetryLine.isEmpty {
                        Button {
                            coordinator.showStatsOverlay.toggle()
                        } label: {
                            Text(verbatim: coordinator.liveTelemetryLine)
                                .font(.system(size: 10.5, weight: .medium, design: .monospaced))
                                .foregroundStyle(coordinator.showStatsOverlay ? CinemaIOSTheme.amberGlow : .white.opacity(0.72))
                                .lineLimit(1)
                        }
                        .buttonStyle(.plain)
                    }
                }

                Spacer()

                CinemaIOSAirPlayPicker()
                    .frame(width: 36, height: 36)
                    .cinemaGlassCapsule(interactive: true)
                    .accessibilityLabel("音频输出（AirPlay 音频）")

                Button {
                    coordinator.openAskNijikaCurrentLine()
                } label: {
                    Image(systemName: "bubble.left")
                        .font(.system(size: 14, weight: .medium))
                        .foregroundStyle(.white)
                        .frame(width: 36, height: 36)
                        .cinemaGlassCapsule(interactive: true)
                }

                Button {
                    isScreenLocked = true
                    showControls = false
                } label: {
                    Image(systemName: "lock.open")
                        .font(.system(size: 14, weight: .medium))
                        .foregroundStyle(.white)
                        .frame(width: 36, height: 36)
                        .cinemaGlassCapsule(interactive: true)
                }

                Button {
                    if geo.size.width > geo.size.height {
                        CinemaOrientationController.shared.lockPortrait()
                    } else {
                        CinemaOrientationController.shared.allowPlaybackRotation(preferLandscape: true)
                    }
                } label: {
                    Image(systemName: "rotate.right")
                        .font(.system(size: 14, weight: .medium))
                        .foregroundStyle(.white)
                        .frame(width: 36, height: 36)
                        .cinemaGlassCapsule(interactive: true)
                }
            }
            .padding(.horizontal, 16)
            .padding(.top, 12)
            .padding(.bottom, 18)
            .background(
                LinearGradient(colors: [.black.opacity(0.75), .clear], startPoint: .top, endPoint: .bottom)
                    .ignoresSafeArea(edges: .top)
            )

            Spacer()

            // 底部控制坞
            VStack(spacing: 10) {
                HStack(spacing: 10) {
                    let shownPos = dragScrubPos ?? coordinator.position
                    Text(cinemaFmtTime(shownPos))
                        .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(.white.opacity(0.9))

                    CinemaIOSScrubBar(
                        value: shownPos,
                        duration: coordinator.duration,
                        bufferedFraction: coordinator.bufferedFraction,
                        introRange: coordinator.introEnd.map { (coordinator.introStart, $0) },
                        onScrubStart: {
                            hideControlsTask?.cancel()
                        },
                        onScrubChange: { target in
                            dragScrubPos = target
                        },
                        onScrubEnd: { target in
                            dragScrubPos = nil
                            coordinator.seekAbsolute(target, exact: true)
                            scheduleAutoHide()
                        }
                    )

                    Text(coordinator.duration > 0 ? cinemaFmtTime(coordinator.duration) : "–:––")
                        .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                        .foregroundStyle(.white.opacity(0.68))
                }

                HStack(spacing: 12) {
                    Button { coordinator.togglePause(); scheduleAutoHide() } label: {
                        Image(systemName: coordinator.isPaused ? "play.fill" : "pause.fill")
                            .font(.system(size: 20, weight: .semibold))
                            .foregroundStyle(.white)
                            .frame(width: 38, height: 34)
                    }

                    if coordinator.currentInfo?.next != nil {
                        Button { coordinator.playNext() } label: {
                            Image(systemName: "forward.end.fill")
                                .font(.system(size: 15, weight: .semibold))
                                .foregroundStyle(.white.opacity(0.88))
                                .frame(width: 32, height: 34)
                        }
                    }

                    Spacer()

                    // 统一轻透胶囊底栏：弹幕直达开关+换源抽屉，字幕不再孤立为裸图标
                    HStack(spacing: 8) {
                        Button {
                            openDrawer(.danmaku)
                        } label: {
                            HStack(spacing: 5) {
                                Circle()
                                    .fill(coordinator.danmakuEnabled ? CinemaIOSTheme.amberGlow : Color.white.opacity(0.32))
                                    .frame(width: 6, height: 6)
                                Text("弹幕")
                                    .font(.system(size: 12, weight: .semibold))
                            }
                            .foregroundStyle(coordinator.danmakuEnabled ? CinemaIOSTheme.primary : .white.opacity(0.84))
                            .padding(.horizontal, 11)
                            .frame(height: 30)
                            .background(Color.white.opacity(coordinator.danmakuEnabled ? 0.18 : 0.11), in: Capsule())
                        }

                        Button { openDrawer(.subtitles) } label: {
                            HStack(spacing: 4) {
                                Image(systemName: "captions.bubble")
                                    .font(.system(size: 11.5, weight: .semibold))
                                Text("字幕")
                                    .font(.system(size: 12, weight: .semibold))
                            }
                            .foregroundStyle(coordinator.activeSubID != "no" ? CinemaIOSTheme.primary : .white.opacity(0.84))
                            .padding(.horizontal, 11)
                            .frame(height: 30)
                            .background(Color.white.opacity(coordinator.activeSubID != "no" ? 0.18 : 0.11), in: Capsule())
                        }

                        if geo.size.width >= 520,
                           coordinator.audioTracks.count > 1 || (coordinator.currentInfo?.versions.count ?? 0) > 1 {
                            Button { openDrawer(.audio) } label: {
                                Text("音轨")
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(.white.opacity(0.9))
                                    .padding(.horizontal, 11)
                                    .frame(height: 30)
                                    .background(Color.white.opacity(0.11), in: Capsule())
                            }
                        }

                        if (coordinator.currentInfo?.episodes.count ?? 0) > 1 {
                            Button { openDrawer(.episodes) } label: {
                                Text("选集")
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(.white.opacity(0.92))
                                    .padding(.horizontal, 11)
                                    .frame(height: 30)
                                    .background(Color.white.opacity(0.11), in: Capsule())
                            }
                        }

                        Button { openDrawer(.settings) } label: {
                            Text(coordinator.speed == 1.0 ? "1×" : String(format: "%.2g×", coordinator.speed))
                                .font(.system(size: 12, weight: .semibold, design: .monospaced))
                                .foregroundStyle(abs(coordinator.speed - 1.0) > 0.01 ? CinemaIOSTheme.amberGlow : .white.opacity(0.92))
                                .padding(.horizontal, 11)
                                .frame(height: 30)
                                .background(Color.white.opacity(0.11), in: Capsule())
                        }
                    }
                }
            }
            .padding(.horizontal, 16)
            .padding(.top, 14)
            .padding(.bottom, 16)
            .background(
                LinearGradient(colors: [.clear, .black.opacity(0.82)], startPoint: .top, endPoint: .bottom)
                    .ignoresSafeArea(edges: .bottom)
            )
        }
    }

    private func inspectorDrawer(_ tab: CinemaIOSInspectorTab) -> some View {
        VStack(spacing: 0) {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    ForEach(CinemaIOSInspectorTab.allCases, id: \.self) { t in
                        if t != .episodes || (coordinator.currentInfo?.episodes.count ?? 0) > 1 {
                            Button(t.rawValue) { activeDrawer = t }
                                .font(.system(size: 12.5, weight: tab == t ? .semibold : .regular))
                                .foregroundStyle(tab == t ? .black : .white.opacity(0.8))
                                .padding(.horizontal, 11)
                                .frame(height: 28)
                                .background(tab == t ? Color.white : Color.white.opacity(0.10), in: Capsule())
                        }
                    }
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 12)
            }

            Divider().overlay(Color.white.opacity(0.12))

            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    switch tab {
                    case .episodes: episodesDrawerBody
                    case .audio: audioDrawerBody
                    case .subtitles: subtitlesDrawerBody
                    case .danmaku: danmakuDrawerBody
                    case .settings: playbackDrawerBody
                    }
                }
                .padding(14)
            }
        }
        .background(.ultraThinMaterial)
        .overlay(alignment: .leading) {
            Rectangle().fill(Color.white.opacity(0.14)).frame(width: 0.5)
        }
    }

    @ViewBuilder
    private var episodesDrawerBody: some View {
        let episodes = coordinator.currentInfo?.episodes ?? []
        VStack(spacing: 0) {
            ForEach(Array(episodes.enumerated()), id: \.element.id) { idx, ep in
                let current = ep.id == coordinator.currentInfo?.id
                Button {
                    activeDrawer = nil
                    coordinator.playEpisode(id: ep.id)
                } label: {
                    HStack(spacing: 11) {
                        ZStack(alignment: .bottomLeading) {
                            CinemaIOSRemoteImage(
                                urlString: ep.still,
                                fallbackSymbol: "play.rectangle",
                                targetPixelSize: CGSize(width: 220, height: 124)
                            )
                            .frame(width: 96, height: 54)
                            .clipShape(RoundedRectangle(cornerRadius: 7, style: .continuous))
                            .overlay(
                                RoundedRectangle(cornerRadius: 7, style: .continuous)
                                    .strokeBorder(
                                        current ? CinemaIOSTheme.amberGlow.opacity(0.8) : Color.white.opacity(0.10),
                                        lineWidth: current ? 1.2 : 0.5
                                    )
                            )

                            if ep.progress.percent > 0.5 && !ep.progress.played {
                                CinemaIOSProgressBar(percent: ep.progress.percent, height: 2.5)
                                    .padding(.horizontal, 4)
                                    .padding(.bottom, 4)
                            }
                        }

                        VStack(alignment: .leading, spacing: 3) {
                            HStack(spacing: 6) {
                                if let num = ep.episode {
                                    Text("E\(num)")
                                        .font(.system(size: 11, weight: .semibold, design: .monospaced))
                                        .foregroundStyle(current ? CinemaIOSTheme.amberGlow : .white.opacity(0.55))
                                }
                                if ep.progress.played {
                                    Image(systemName: "checkmark")
                                        .font(.system(size: 9.5, weight: .bold))
                                        .foregroundStyle(CinemaIOSTheme.emerald.opacity(0.85))
                                }
                                Spacer()
                                if let secs = ep.runtime, secs >= 60 {
                                    Text("\(secs / 60)m")
                                        .font(.system(size: 10.5, design: .monospaced))
                                        .foregroundStyle(.white.opacity(0.45))
                                }
                            }
                            Text(ep.label.isEmpty ? ep.name : ep.label)
                                .font(.system(size: 13, weight: current ? .semibold : .medium))
                                .foregroundStyle(current ? CinemaIOSTheme.amberGlow : .white.opacity(0.92))
                                .lineLimit(2)
                                .multilineTextAlignment(.leading)
                        }
                    }
                    .padding(.vertical, 9)
                    .padding(.horizontal, 6)
                    .background(
                        current ? Color.white.opacity(0.08) : Color.clear,
                        in: RoundedRectangle(cornerRadius: 9, style: .continuous)
                    )
                }
                .buttonStyle(.plain)

                if idx < episodes.count - 1 {
                    Rectangle()
                        .fill(Color.white.opacity(0.08))
                        .frame(height: 0.5)
                }
            }
        }
    }

    @ViewBuilder
    private var audioDrawerBody: some View {
        if let versions = coordinator.currentInfo?.versions, versions.count > 1 {
            drawerSectionHeader("片源版本")
            VStack(spacing: 4) {
                ForEach(versions) { ver in
                    let active = ver.selected || ver.id == coordinator.currentInfo?.source
                    Button {
                        guard !active else { return }
                        activeDrawer = nil
                        coordinator.switchVersion(sourceID: ver.id)
                    } label: {
                        HStack(spacing: 8) {
                            Text(ver.label.isEmpty ? ver.name : ver.label)
                                .font(.system(size: 12.5, weight: active ? .semibold : .regular))
                                .lineLimit(2)
                                .multilineTextAlignment(.leading)
                            Spacer()
                            if active {
                                Image(systemName: "checkmark")
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(CinemaIOSTheme.amberGlow)
                            }
                        }
                        .foregroundStyle(active ? CinemaIOSTheme.amberGlow : .white.opacity(0.9))
                        .padding(.horizontal, 10)
                        .padding(.vertical, 9)
                        .background(Color.white.opacity(active ? 0.13 : 0.04), in: RoundedRectangle(cornerRadius: 8))
                    }
                    .buttonStyle(.plain)
                }
            }
            Divider().overlay(Color.white.opacity(0.10))
        }

        drawerSectionHeader("音轨")
        VStack(spacing: 4) {
            ForEach(coordinator.audioTracks, id: \.id) { tr in
                let active = tr.id == coordinator.activeAudioID
                Button {
                    coordinator.selectAudioTrack(tr.id)
                } label: {
                    HStack {
                        Text(tr.label).font(.system(size: 13)).lineLimit(2)
                        Spacer()
                        if active {
                            Image(systemName: "checkmark")
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundStyle(CinemaIOSTheme.amberGlow)
                        }
                    }
                    .foregroundStyle(active ? CinemaIOSTheme.amberGlow : .white.opacity(0.9))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 9)
                    .background(Color.white.opacity(active ? 0.13 : 0.04), in: RoundedRectangle(cornerRadius: 8))
                }
                .buttonStyle(.plain)
            }
        }

        Divider().overlay(Color.white.opacity(0.10))
        HStack {
            VStack(alignment: .leading, spacing: 2) {
                Text("音频输出（AirPlay / 蓝牙）")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(.white.opacity(0.92))
                Text("仅路由声音设备，画面留在手机播放")
                    .font(.system(size: 11))
                    .foregroundStyle(.white.opacity(0.5))
            }
            Spacer()
            CinemaIOSAirPlayPicker()
                .frame(width: 34, height: 34)
                .cinemaGlassCapsule(interactive: true)
        }
        .padding(.vertical, 4)
    }

    @ViewBuilder
    private var subtitlesDrawerBody: some View {
        drawerSectionHeader("主字幕")
        VStack(spacing: 4) {
            let offActive = coordinator.activeSubID == "no"
            Button { coordinator.selectSubTrack("no") } label: {
                HStack {
                    Text("关闭主字幕").font(.system(size: 13))
                    Spacer()
                    if offActive {
                        Image(systemName: "checkmark")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(CinemaIOSTheme.amberGlow)
                    }
                }
                .foregroundStyle(offActive ? CinemaIOSTheme.amberGlow : .white.opacity(0.8))
                .padding(.horizontal, 10)
                .padding(.vertical, 8)
                .background(Color.white.opacity(offActive ? 0.12 : 0.03), in: RoundedRectangle(cornerRadius: 8))
            }
            .buttonStyle(.plain)

            ForEach(coordinator.subTracks, id: \.id) { tr in
                let active = tr.id == coordinator.activeSubID
                Button {
                    coordinator.selectSubTrack(tr.id)
                } label: {
                    HStack {
                        Text(tr.label).font(.system(size: 13)).lineLimit(2)
                        Spacer()
                        if active {
                            Image(systemName: "checkmark")
                                .font(.system(size: 12, weight: .semibold))
                                .foregroundStyle(CinemaIOSTheme.amberGlow)
                        }
                    }
                    .foregroundStyle(active ? CinemaIOSTheme.amberGlow : .white.opacity(0.9))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 8)
                    .background(Color.white.opacity(active ? 0.13 : 0.04), in: RoundedRectangle(cornerRadius: 8))
                }
                .buttonStyle(.plain)
            }
        }

        if coordinator.subTracks.count > 1 {
            Divider().overlay(Color.white.opacity(0.10))
            drawerSectionHeader("双语顶部次字幕")
            VStack(spacing: 4) {
                let secOff = coordinator.secondarySubID == "no"
                Button { coordinator.selectSubTrack("no", secondary: true) } label: {
                    HStack {
                        Text("关闭次字幕").font(.system(size: 12.5))
                        Spacer()
                        if secOff {
                            Image(systemName: "checkmark")
                                .font(.system(size: 11.5, weight: .semibold))
                                .foregroundStyle(CinemaIOSTheme.amberGlow)
                        }
                    }
                    .foregroundStyle(secOff ? CinemaIOSTheme.amberGlow : .white.opacity(0.75))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 7)
                    .background(Color.white.opacity(secOff ? 0.12 : 0.03), in: RoundedRectangle(cornerRadius: 8))
                }
                .buttonStyle(.plain)

                ForEach(coordinator.subTracks.filter { $0.id != coordinator.activeSubID }, id: \.id) { tr in
                    let active = tr.id == coordinator.secondarySubID
                    Button {
                        coordinator.selectSubTrack(tr.id, secondary: true)
                    } label: {
                        HStack {
                            Text(tr.label).font(.system(size: 12.5)).lineLimit(2)
                            Spacer()
                            if active {
                                Image(systemName: "checkmark")
                                    .font(.system(size: 11.5, weight: .semibold))
                                    .foregroundStyle(CinemaIOSTheme.amberGlow)
                            }
                        }
                        .foregroundStyle(active ? CinemaIOSTheme.amberGlow : .white.opacity(0.88))
                        .padding(.horizontal, 10)
                        .padding(.vertical, 7)
                        .background(Color.white.opacity(active ? 0.13 : 0.04), in: RoundedRectangle(cornerRadius: 8))
                    }
                    .buttonStyle(.plain)
                }
            }
        }

        Divider().overlay(Color.white.opacity(0.10))
        drawerSectionHeader("字号 · \(Int(round(coordinator.subScale * 100)))%")
        CinemaIOSFlowLayout(spacing: 7, lineSpacing: 7) {
            ForEach([("小", 0.85), ("标准", 1.0), ("大", 1.2), ("特大", 1.4)], id: \.0) { label, val in
                let active = abs(coordinator.subScale - val) < 0.04
                drawerChip(label, active: active) { coordinator.setSubScale(val) }
            }
        }

        Divider().overlay(Color.white.opacity(0.10))
        Button {
            coordinator.searchOnlineSubtitles(lang: "chi")
        } label: {
            Label(coordinator.subSearching ? "正在搜索中文字幕…" : "在线搜索中文字幕", systemImage: "magnifyingglass")
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(Color.black.opacity(0.92))
                .frame(maxWidth: .infinity)
                .frame(height: 34)
                .background(CinemaIOSTheme.primary, in: Capsule())
        }
        .disabled(coordinator.subSearching)

        let hasPrimarySub = coordinator.activeSubID != "no"
        ForEach(coordinator.subSearchItems.prefix(8)) { sub in
            HStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(sub.name).font(.system(size: 12)).foregroundStyle(.white).lineLimit(2)
                    Text("\(sub.provider) · \(sub.format)").font(.system(size: 10.5)).foregroundStyle(.white.opacity(0.5))
                }
                Spacer()
                Button("选用") { coordinator.downloadOnlineSubtitle(sub, secondary: false) }
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(CinemaIOSTheme.primary)
                if hasPrimarySub {
                    Button("叠双语") { coordinator.downloadOnlineSubtitle(sub, secondary: true) }
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(.white.opacity(0.78))
                }
            }
            .padding(.vertical, 7)
            .overlay(alignment: .bottom) {
                Rectangle().fill(Color.white.opacity(0.08)).frame(height: 0.5)
            }
        }

        DisclosureGroup(isExpanded: $showSubTiming) {
            VStack(alignment: .leading, spacing: 10) {
                Slider(
                    value: Binding(
                        get: { coordinator.subScale },
                        set: { coordinator.setSubScale($0) }
                    ),
                    in: 0.6...1.8,
                    step: 0.05
                )
                .tint(CinemaIOSTheme.amber)

                Text("字幕时间偏移（\(String(format: "%+.1fs", coordinator.subDelay))）")
                    .font(.system(size: 11.5))
                    .foregroundStyle(.white.opacity(0.6))
                CinemaIOSFlowLayout(spacing: 6, lineSpacing: 6) {
                    drawerChip("-0.5s", active: false, mono: true) { coordinator.adjustSubDelay(-0.5) }
                    drawerChip("-0.1s", active: false, mono: true) { coordinator.adjustSubDelay(-0.1) }
                    drawerChip("归零", active: abs(coordinator.subDelay) < 0.01) { coordinator.adjustSubDelay(nil) }
                    drawerChip("+0.1s", active: false, mono: true) { coordinator.adjustSubDelay(0.1) }
                    drawerChip("+0.5s", active: false, mono: true) { coordinator.adjustSubDelay(0.5) }
                }
            }
            .padding(.top, 8)
        } label: {
            Text("高级微调（字号滑块 / 时间偏移）")
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(.white.opacity(0.65))
        }
        .tint(.white.opacity(0.65))
    }

    @ViewBuilder
    private var danmakuDrawerBody: some View {
        Toggle("显示弹幕（\(coordinator.danmakuCount) 条）", isOn: Binding(
            get: { coordinator.danmakuEnabled },
            set: { _ in coordinator.toggleDanmaku() }
        ))
        .font(.system(size: 13.5, weight: .semibold))
        .tint(CinemaIOSTheme.amber)

        if !coordinator.danmakuMatchedTitle.isEmpty {
            Text("已匹配：\(coordinator.danmakuMatchedTitle)")
                .font(.system(size: 11.5))
                .foregroundStyle(.white.opacity(0.6))
        }

        Divider().overlay(Color.white.opacity(0.10))
        drawerSectionHeader("透明度")
        CinemaIOSFlowLayout(spacing: 7, lineSpacing: 7) {
            ForEach([("轻 50%", 0.50), ("标准 82%", 0.82), ("清晰 96%", 0.96)], id: \.0) { label, val in
                drawerChip(label, active: abs(coordinator.danmakuOpacity - val) < 0.06) {
                    coordinator.setDanmakuOpacity(val)
                }
            }
        }

        drawerSectionHeader("显示区域")
        CinemaIOSFlowLayout(spacing: 7, lineSpacing: 7) {
            ForEach([("顶部 1/4", 0.25), ("半屏", 0.50), ("3/4 屏", 0.75)], id: \.0) { label, val in
                drawerChip(label, active: abs(coordinator.danmakuArea - val) < 0.06) {
                    coordinator.setDanmakuArea(val)
                }
            }
        }

        if !coordinator.danmakuCandidates.isEmpty {
            Divider().overlay(Color.white.opacity(0.10))
            drawerSectionHeader("切换弹幕源")
            VStack(spacing: 4) {
                ForEach(coordinator.danmakuCandidates.prefix(6), id: \.sourceKey) { cand in
                    Button {
                        coordinator.requestDanmakuLoad(query: nil, sourceKey: cand.sourceKey)
                    } label: {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(cand.title)
                                .font(.system(size: 12.5, weight: .medium))
                                .foregroundStyle(.white.opacity(0.92))
                                .lineLimit(1)
                            Text("\(cand.sourceTag) · \(cand.danmakuCount) 条")
                                .font(.system(size: 11))
                                .foregroundStyle(.white.opacity(0.5))
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 8)
                        .background(Color.white.opacity(0.05), in: RoundedRectangle(cornerRadius: 8))
                    }
                    .buttonStyle(.plain)
                }
            }
        }

        DisclosureGroup(isExpanded: $showDanmakuOffset) {
            VStack(alignment: .leading, spacing: 8) {
                Text("当前偏移：\(String(format: "%+.1fs", coordinator.danmakuOffset))")
                    .font(.system(size: 11.5, design: .monospaced))
                    .foregroundStyle(.white.opacity(0.6))
                CinemaIOSFlowLayout(spacing: 6, lineSpacing: 6) {
                    drawerChip("-5s", active: false, mono: true) { coordinator.adjustDanmakuOffset(-5) }
                    drawerChip("-1s", active: false, mono: true) { coordinator.adjustDanmakuOffset(-1) }
                    drawerChip("归零", active: abs(coordinator.danmakuOffset) < 0.01) { coordinator.adjustDanmakuOffset(nil) }
                    drawerChip("+1s", active: false, mono: true) { coordinator.adjustDanmakuOffset(1) }
                    drawerChip("+5s", active: false, mono: true) { coordinator.adjustDanmakuOffset(5) }
                }
            }
            .padding(.top, 8)
        } label: {
            Text("时间轴偏移（\(String(format: "%+.1fs", coordinator.danmakuOffset))）")
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(.white.opacity(0.65))
        }
        .tint(.white.opacity(0.65))
    }

    @ViewBuilder
    private var playbackDrawerBody: some View {
        if !coordinator.detailedStatsText.isEmpty {
            drawerSectionHeader("实时码率与网络")
            Text(coordinator.detailedStatsText)
                .font(.system(size: 11, design: .monospaced))
                .foregroundStyle(.white.opacity(0.84))
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(10)
                .background(Color.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            drawerChip(coordinator.showStatsOverlay ? "隐藏左上角常驻浮层" : "左上角常驻显示", active: coordinator.showStatsOverlay) {
                coordinator.showStatsOverlay.toggle()
            }
            Divider().overlay(Color.white.opacity(0.10))
        }

        drawerSectionHeader("播放倍速")
        CinemaIOSFlowLayout(spacing: 7, lineSpacing: 7) {
            ForEach([0.75, 1.0, 1.25, 1.5, 2.0, 3.0], id: \.self) { r in
                drawerChip(String(format: "%.2g×", r), active: abs(coordinator.speed - r) < 0.02, mono: true) {
                    coordinator.setSpeed(r)
                }
            }
        }

        Divider().overlay(Color.white.opacity(0.10))
        Toggle("铺满全屏（裁切黑边）", isOn: Binding(
            get: { coordinator.aspectFill },
            set: { _ in coordinator.toggleAspectFill() }
        ))
        .font(.system(size: 13))
        .tint(CinemaIOSTheme.amber)

        Divider().overlay(Color.white.opacity(0.10))
        drawerSectionHeader("Anime4K 实时动漫超分（默认关省电）")
        CinemaIOSFlowLayout(spacing: 7, lineSpacing: 7) {
            ForEach(Anime4KPreset.allCases, id: \.self) { p in
                drawerChip(p.shortLabel, active: coordinator.anime4k == p) {
                    coordinator.setAnime4K(p)
                }
            }
        }

        if !(coordinator.currentInfo?.seriesId ?? "").isEmpty {
            Divider().overlay(Color.white.opacity(0.10))
            drawerSectionHeader("片头跳过记忆")
            Button {
                coordinator.saveCurrentPosAsIntroEnd()
            } label: {
                Label("设当前时刻（\(cinemaFmtTime(coordinator.position))）为本剧片头终点", systemImage: "flag.checkered")
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(.white.opacity(0.9))
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 9)
                    .background(Color.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 8))
            }
            .buttonStyle(.plain)
        }

        Divider().overlay(Color.white.opacity(0.10))
        DisclosureGroup(isExpanded: $showAdvancedTools) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("本地视频缓存")
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(.white.opacity(0.9))
                    Text(videoCacheBytes.map { "已占用 \(CinemaPlaybackPolicy.formatCacheBytes($0))" } ?? "计算中…")
                        .font(.system(size: 11.5, design: .monospaced))
                        .foregroundStyle(.white.opacity(0.55))
                }
                Spacer()
                Button {
                    guard !clearingVideoCache else { return }
                    clearingVideoCache = true
                    Task {
                        await CinemaDiskCache.shared.clearAsync()
                        videoCacheBytes = await CinemaDiskCache.shared.currentBytesAsync()
                        clearingVideoCache = false
                        coordinator.showHUD("已清空本地视频缓存", symbol: "trash")
                    }
                } label: {
                    Text(clearingVideoCache ? "清空中…" : "清空")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 12)
                        .frame(height: 28)
                        .background(Color.white.opacity(0.14), in: Capsule())
                }
                .disabled(clearingVideoCache)
            }
            .padding(.top, 8)
        } label: {
            Text("高级画面与工具")
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(.white.opacity(0.65))
        }
        .tint(.white.opacity(0.65))
    }

    private func drawerSectionHeader(_ title: String) -> some View {
        Text(title)
            .font(.system(size: 11.5, weight: .semibold))
            .foregroundStyle(.white.opacity(0.55))
    }

    private func drawerChip(_ title: String, active: Bool, mono: Bool = false, action: @escaping () -> Void) -> some View {
        Button(title, action: action)
            .font(.system(size: 12, weight: active ? .semibold : .medium, design: mono ? .monospaced : .default))
            .foregroundStyle(active ? Color.black.opacity(0.92) : .white.opacity(0.9))
            .padding(.horizontal, 11)
            .frame(height: 28)
            .background(active ? CinemaIOSTheme.primary : Color.white.opacity(0.10), in: Capsule())
            .buttonStyle(.plain)
    }

    private func openDrawer(_ tab: CinemaIOSInspectorTab) {
        hideControlsTask?.cancel()
        withAnimation(.snappy(duration: 0.22)) {
            activeDrawer = tab
        }
    }

    private func revealControls() {
        withAnimation(.easeOut(duration: 0.16)) { showControls = true }
        scheduleAutoHide()
    }

    private func scheduleAutoHide() {
        hideControlsTask?.cancel()
        hideControlsTask = Task {
            try? await Task.sleep(for: .seconds(3.2))
            guard !Task.isCancelled, !coordinator.isPaused, activeDrawer == nil, dragScrubPos == nil else { return }
            withAnimation(.easeOut(duration: 0.2)) { showControls = false }
        }
    }
}

private struct MPVVideoRepresentable: UIViewRepresentable {
    let videoView: MPVMetalVideoView
    func makeUIView(context: Context) -> MPVMetalVideoView { videoView }
    func updateUIView(_ uiView: MPVMetalVideoView, context: Context) {}
}

private struct DanmakuRepresentable: UIViewRepresentable {
    let danmakuView: CinemaDanmakuView
    func makeUIView(context: Context) -> CinemaDanmakuView { danmakuView }
    func updateUIView(_ uiView: CinemaDanmakuView, context: Context) {}
}

private struct CinemaIOSAirPlayPicker: UIViewRepresentable {
    func makeUIView(context: Context) -> AVRoutePickerView {
        let picker = AVRoutePickerView()
        picker.tintColor = .white
        picker.activeTintColor = UIColor(CinemaIOSTheme.amberGlow)
        // libmpv Metal 画面不走 AVPlayer 视频投屏，仅路由音频（AirPods / HomePod / AirPlay 音响），避免误导用户点 Apple TV 无画面
        picker.prioritizesVideoDevices = false
        picker.accessibilityLabel = "音频输出（AirPlay 音频）"
        return picker
    }
    func updateUIView(_ uiView: AVRoutePickerView, context: Context) {}
}

/// 带双层缓冲轨（`bufferedFraction`）与片头区段高亮的触控进度条。
private struct CinemaIOSScrubBar: View {
    let value: Double
    let duration: Double
    let bufferedFraction: Double
    let introRange: (start: Double, end: Double)?
    let onScrubStart: () -> Void
    let onScrubChange: (Double) -> Void
    let onScrubEnd: (Double) -> Void

    @State private var isDragging = false

    private var playedFraction: CGFloat {
        guard duration > 0 else { return 0 }
        return CGFloat(max(0, min(1, value / duration)))
    }

    private var clampedBuffered: CGFloat {
        CGFloat(max(0, min(1, bufferedFraction)))
    }

    var body: some View {
        GeometryReader { geo in
            let w = max(1, geo.size.width)
            let trackH: CGFloat = isDragging ? 6 : 4
            let knobSize: CGFloat = isDragging ? 16 : 12

            ZStack(alignment: .leading) {
                Capsule()
                    .fill(Color.white.opacity(0.22))
                    .frame(height: trackH)

                if clampedBuffered > 0 {
                    Capsule()
                        .fill(Color.white.opacity(0.42))
                        .frame(width: w * clampedBuffered, height: trackH)
                }

                if let intro = introRange, duration > 0, intro.end > intro.start {
                    let sx = w * CGFloat(max(0, min(1, intro.start / duration)))
                    let ex = w * CGFloat(max(0, min(1, intro.end / duration)))
                    if ex > sx + 2 {
                        Rectangle()
                            .fill(CinemaIOSTheme.amberGlow.opacity(0.45))
                            .frame(width: ex - sx, height: trackH)
                            .offset(x: sx)
                    }
                }

                Capsule()
                    .fill(CinemaIOSTheme.amber)
                    .frame(width: max(trackH, w * playedFraction), height: trackH)

                Circle()
                    .fill(Color.white)
                    .shadow(color: .black.opacity(0.4), radius: 3, y: 1)
                    .frame(width: knobSize, height: knobSize)
                    .offset(x: max(0, min(w - knobSize, w * playedFraction - knobSize / 2)))
            }
            .frame(maxHeight: .infinity)
            .contentShape(Rectangle())
            .gesture(
                DragGesture(minimumDistance: 0)
                    .onChanged { g in
                        guard duration > 0 else { return }
                        if !isDragging {
                            isDragging = true
                            onScrubStart()
                        }
                        let frac = max(0, min(1, Double(g.location.x / w)))
                        onScrubChange(frac * duration)
                    }
                    .onEnded { g in
                        guard duration > 0 else { isDragging = false; return }
                        let frac = max(0, min(1, Double(g.location.x / w)))
                        isDragging = false
                        onScrubEnd(frac * duration)
                    }
            )
        }
        .frame(height: 28)
    }
}
