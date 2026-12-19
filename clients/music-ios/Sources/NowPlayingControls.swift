import SwiftUI

/// Isolated child view so high-frequency `player.position` updates never invalidate `NowPlayingView.body` during zoom transitions.
struct LiveLyricTeaserRow: View {
    @Bindable var store: YinqiStore
    let statusLine: String
    let onTap: () -> Void

    var body: some View {
        let activeIdx = LyricModel.activeIndex(
            in: store.currentLyricItems,
            atSeconds: store.player.position,
            offsetSeconds: store.lyricOffsetSeconds
        )
        let currentText: String? = {
            if let idx = activeIdx, store.currentLyricItems.indices.contains(idx) {
                let item = store.currentLyricItems[idx]
                if let line = item.lineText { return line }
                if case .interlude = item.kind { return "♪ 间奏" }
            }
            return store.currentLyricItems.first(where: \.isPlayableLine)?.lineText
        }()

        Button(action: onTap) {
            Group {
                if store.player.failure != nil {
                    Label("播放失败，点此重试", systemImage: "arrow.clockwise")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(YinqiTheme.amberOnDark)
                } else if let currentText, !currentText.isEmpty {
                    Text(currentText)
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(.white.opacity(0.68))
                        .lineLimit(1)
                } else if store.isLoadingLyrics {
                    Text("正在加载歌词…")
                        .font(.caption)
                        .foregroundStyle(.white.opacity(0.45))
                } else if !statusLine.isEmpty {
                    Text(statusLine)
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.white.opacity(0.48))
                        .lineLimit(1)
                } else {
                    Text(" ")
                        .font(.caption)
                }
            }
            .frame(maxWidth: .infinity)
            .frame(height: 22)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

// MARK: - Scrub-Safe Horizontal Progress Bar (P0 Touch-Down Exclusive Lock, Zero Diagonal Dead Zone)

struct ScrubProgressBar: View {
    let player: MusicPlayer
    var centerBadge: String? = nil
    var compact: Bool = false
    var ink: Color = .white
    var darkInk: Bool = false
    var sectionStarts: [Double] = []
    var onInteraction: (() -> Void)? = nil
    var onScrubStateChanged: ((Bool) -> Void)? = nil
    @State private var isTouchActive = false
    @State private var isScrubbing = false
    @State private var scrubTime: Double = 0
    @State private var dragStartTime: Double = 0
    @State private var lastCrossedSectionIndex: Int?
    @State private var lastHitEdge: Int = 0
    @State private var sectionHapticTrigger: Int = 0
    @State private var edgeHapticTrigger: Int = 0
    @State private var commitHapticTrigger: Int = 0
    @GestureState private var isGestureTouching = false

    private func releaseScrubLock() {
        let wasActive = isTouchActive || isScrubbing
        isTouchActive = false
        isScrubbing = false
        lastCrossedSectionIndex = nil
        lastHitEdge = 0
        if wasActive {
            onScrubStateChanged?(false)
        }
    }

    /// Computes smooth scrubbed time relative to `anchorTime` with vertical precision scaling:
    /// pulling a finger vertically away from the scrubber smoothly slows movement (0.5× / 0.25×) for fine control.
    static func scrubTargetTime(
        anchorTime: Double,
        translationX: CGFloat,
        translationY: CGFloat,
        trackWidth: CGFloat,
        duration: Double
    ) -> Double {
        let safeWidth = max(1, trackWidth)
        let safeDuration = max(0, duration)
        guard safeDuration > 0 else { return 0 }
        let absY = abs(translationY)
        let speed: Double
        if absY >= 100 {
            speed = 0.25
        } else if absY >= 48 {
            speed = 0.5
        } else {
            speed = 1.0
        }
        let deltaSeconds = (Double(translationX) / Double(safeWidth)) * safeDuration * speed
        return min(safeDuration, max(0, anchorTime + deltaSeconds))
    }

    private func sectionIndex(for time: Double) -> Int? {
        guard !sectionStarts.isEmpty else { return nil }
        return sectionStarts.lastIndex { $0 <= time }
    }

    var body: some View {
        let total = max(1, player.duration)
        let current = isScrubbing ? scrubTime : player.position
        let progress = min(max(0, current / total), 1)
        let idleHeight: CGFloat = compact ? 3.5 : 5
        let activeHeight: CGFloat = compact ? 6.5 : 8

        VStack(spacing: compact ? 5 : 6) {
            GeometryReader { geo in
                let width = max(1, geo.size.width)
                ZStack(alignment: .leading) {
                    Capsule()
                        .fill(ink.opacity(compact ? 0.24 : 0.22))
                        .frame(height: isScrubbing ? activeHeight : idleHeight)
                    Capsule()
                        .fill(ink.opacity(isScrubbing ? 1.0 : 0.94))
                        .frame(width: width * progress, height: isScrubbing ? activeHeight : idleHeight)
                    if isScrubbing && !sectionStarts.isEmpty {
                        ForEach(sectionStarts, id: \.self) { sec in
                            let ratio = sec / total
                            if ratio > 0.03 && ratio < 0.97 {
                                Capsule()
                                    .fill(darkInk ? Color.white.opacity(0.65) : Color.black.opacity(0.45))
                                    .frame(width: 2, height: activeHeight)
                                    .offset(x: width * ratio - 1)
                            }
                        }
                    }
                }
                .shadow(color: compact && !darkInk ? .black.opacity(0.40) : .clear, radius: 4, y: 1)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .contentShape(Rectangle().inset(by: -12))
                .highPriorityGesture(
                    DragGesture(minimumDistance: 0, coordinateSpace: .local)
                        .updating($isGestureTouching) { _, touching, _ in
                            touching = true
                        }
                        .onChanged { value in
                            if !isTouchActive {
                                isTouchActive = true
                                let thumbX = CGFloat(min(max(0, player.position / total), 1)) * width
                                // Grabbing near the current playhead anchors at `player.position` (zero jump);
                                // dragging from a distant point on the bar anchors cleanly at the touched spot.
                                if abs(value.startLocation.x - thumbX) <= 26 {
                                    dragStartTime = player.position
                                } else {
                                    let startRatio = min(max(0, value.startLocation.x / width), 1)
                                    dragStartTime = startRatio * total
                                }
                                scrubTime = dragStartTime
                                onScrubStateChanged?(true)
                                onInteraction?()
                            }
                            let dx = abs(value.translation.width)
                            if !isScrubbing && dx >= 4 {
                                isScrubbing = true
                                lastCrossedSectionIndex = sectionIndex(for: scrubTime)
                                commitHapticTrigger &+= 1
                                onInteraction?()
                            }
                            if isScrubbing {
                                let nextTime = Self.scrubTargetTime(
                                    anchorTime: dragStartTime,
                                    translationX: value.translation.width,
                                    translationY: value.translation.height,
                                    trackWidth: width,
                                    duration: total
                                )
                                scrubTime = nextTime
                                let ratio = nextTime / total
                                let nextSecIdx = sectionIndex(for: nextTime)
                                if nextSecIdx != lastCrossedSectionIndex {
                                    lastCrossedSectionIndex = nextSecIdx
                                    sectionHapticTrigger &+= 1
                                }
                                let edgeState = ratio <= 0.002 ? -1 : (ratio >= 0.998 ? 1 : 0)
                                if edgeState != 0 && edgeState != lastHitEdge {
                                    edgeHapticTrigger &+= 1
                                }
                                lastHitEdge = edgeState
                            }
                        }
                        .onEnded { value in
                            let wasScrubbing = isScrubbing
                            let target = scrubTime
                            let dist = hypot(value.translation.width, value.translation.height)
                            releaseScrubLock()
                            onInteraction?()
                            if wasScrubbing {
                                commitHapticTrigger &+= 1
                                player.seek(to: target)
                            } else if dist < 8 {
                                commitHapticTrigger &+= 1
                                let ratio = min(max(0, value.location.x / width), 1)
                                player.seek(to: ratio * total)
                            }
                        }
                )
                .onChange(of: isGestureTouching) { _, touching in
                    if !touching {
                        releaseScrubLock()
                    }
                }
                .onChange(of: player.current?.id) { _, _ in
                    releaseScrubLock()
                }
                .onDisappear {
                    releaseScrubLock()
                }
                .animation(.easeOut(duration: 0.12), value: isScrubbing)
            }
            .frame(height: compact ? 14 : 18)
            .opacity(player.isSeeking && !isScrubbing ? 0.55 : 1)

            ZStack {
                HStack {
                    Text(formatDuration(current))
                    Spacer()
                    Text("-\(formatDuration(max(0, total - current)))")
                }
                .font(.system(size: 10.5, weight: .medium).monospacedDigit())
                .foregroundStyle(ink.opacity(compact ? 0.70 : 0.55))
                .shadow(color: compact && !darkInk ? .black.opacity(0.58) : .clear, radius: 4, y: 1)

                if let centerBadge, !centerBadge.isEmpty {
                    Text(centerBadge)
                        .font(.system(size: 10, weight: .semibold))
                        .tracking(0.3)
                        .foregroundStyle(ink.opacity(0.72))
                        .padding(.horizontal, 8)
                        .padding(.vertical, 2.5)
                        .background(ink.opacity(0.13), in: .rect(cornerRadius: 5, style: .continuous))
                }
            }
            .frame(height: 17)
        }
        .sensoryFeedback(.selection, trigger: sectionHapticTrigger)
        .sensoryFeedback(.impact(weight: .light, intensity: 0.7), trigger: edgeHapticTrigger)
        .sensoryFeedback(.impact(weight: .light), trigger: commitHapticTrigger)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("播放进度")
        .accessibilityValue("\(formatDuration(current)) / \(formatDuration(total))")
        .accessibilityAdjustableAction { direction in
            switch direction {
            case .increment: player.seek(to: player.position + 10)
            case .decrement: player.seek(to: player.position - 10)
            @unknown default: break
            }
        }
    }
}
