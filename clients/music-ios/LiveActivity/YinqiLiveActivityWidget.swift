import ActivityKit
import AppIntents
import SwiftUI
import WidgetKit

@main
struct YinqiLiveActivityBundle: WidgetBundle {
    var body: some Widget {
        YinqiLiveActivityWidget()
    }
}

struct YinqiLiveActivityWidget: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: YinqiLiveActivityAttributes.self) { context in
            LockScreenLyricView(state: context.state)
                .activityBackgroundTint(Color.black.opacity(0.42))
                .activitySystemActionForegroundColor(.white)
                .widgetURL(YinqiLiveActivityConstants.deepLinkURL)
        } dynamicIsland: { context in
            DynamicIsland {
                // Keep `.center` empty so TrueDepth camera cutout never pushes text out of alignment.
                DynamicIslandExpandedRegion(.leading) {
                    HStack(spacing: 10) {
                        LiveCoverArtView(state: context.state, size: 42, cornerRadius: 10)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(context.state.songTitle)
                                .font(.system(size: 14, weight: .semibold))
                                .foregroundStyle(.white)
                                .lineLimit(1)
                            Text(context.state.artist)
                                .font(.system(size: 11.5))
                                .foregroundStyle(.white.opacity(0.64))
                                .lineLimit(1)
                        }
                        .frame(maxWidth: 165, alignment: .leading)
                    }
                    .padding(.leading, 4)
                    .padding(.top, 2)
                }

                DynamicIslandExpandedRegion(.trailing) {
                    Image(systemName: context.state.isPlaying ? "waveform" : "music.note")
                        .font(.system(size: 15, weight: .medium))
                        .foregroundStyle(expandedAccent(for: context.state))
                        .padding(.trailing, 8)
                        .padding(.top, 6)
                }

                DynamicIslandExpandedRegion(.bottom) {
                    VStack(alignment: .leading, spacing: 9) {
                        VStack(alignment: .leading, spacing: 2.5) {
                            Text(context.state.heroLyricDisplay)
                                .font(.system(size: 16.5, weight: .bold))
                                .tracking(-0.2)
                                .foregroundStyle(.white)
                                .lineLimit(2)
                                .fixedSize(horizontal: false, vertical: true)
                                .contentTransition(.opacity)

                            if let sub = context.state.lyricSub, !sub.isEmpty {
                                Text(sub)
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundStyle(.white.opacity(0.68))
                                    .lineLimit(1)
                            } else if let next = context.state.nextLyricText, !next.isEmpty {
                                Text(next)
                                    .font(.system(size: 11.5))
                                    .foregroundStyle(.white.opacity(0.42))
                                    .lineLimit(1)
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)

                        LiveProgressBar(state: context.state)

                        HStack(spacing: 0) {
                            Button(intent: LiveActivityToggleFavoriteIntent()) {
                                Image(systemName: context.state.isFavorite ? "heart.fill" : "heart")
                                    .font(.system(size: 14, weight: .semibold))
                                    .foregroundStyle(context.state.isFavorite ? expandedAccent(for: context.state) : .white.opacity(0.62))
                                    .frame(width: 36, height: 28)
                            }
                            .buttonStyle(.plain)

                            Spacer()

                            Button(intent: LiveActivityPreviousIntent()) {
                                Image(systemName: "backward.fill")
                                    .font(.system(size: 16, weight: .semibold))
                                    .foregroundStyle(.white.opacity(0.88))
                                    .frame(width: 40, height: 28)
                            }
                            .buttonStyle(.plain)

                            Spacer()

                            Button(intent: LiveActivityTogglePlayIntent()) {
                                Image(systemName: context.state.isPlaying ? "pause.fill" : "play.fill")
                                    .font(.system(size: 20, weight: .bold))
                                    .foregroundStyle(.white)
                                    .frame(width: 44, height: 30)
                            }
                            .buttonStyle(.plain)

                            Spacer()

                            Button(intent: LiveActivityNextIntent()) {
                                Image(systemName: "forward.fill")
                                    .font(.system(size: 16, weight: .semibold))
                                    .foregroundStyle(.white.opacity(0.88))
                                    .frame(width: 40, height: 28)
                            }
                            .buttonStyle(.plain)

                            Spacer()

                            Color.clear.frame(width: 36, height: 28)
                        }
                    }
                    .padding(.horizontal, 8)
                    .padding(.top, 6)
                    .padding(.bottom, 4)
                }
            } compactLeading: {
                LiveCoverArtView(state: context.state, size: 22, cornerRadius: 6)
                    .padding(.leading, 1)
            } compactTrailing: {
                // Restrained width preserves iOS status bar time, signal & battery cleanly;
                // soft right-edge fade replaces harsh ellipsis truncation.
                Text(context.state.compactLyricDisplay)
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(context.state.isPlaying ? .white.opacity(0.94) : .white.opacity(0.62))
                    .lineLimit(1)
                    .fixedSize(horizontal: true, vertical: false)
                    .frame(maxWidth: 84, alignment: .leading)
                    .clipped()
                    .mask(
                        LinearGradient(
                            stops: [
                                .init(color: .black, location: 0.0),
                                .init(color: .black, location: 0.78),
                                .init(color: .clear, location: 1.0)
                            ],
                            startPoint: .leading,
                            endPoint: .trailing
                        )
                    )
                    .padding(.trailing, 2)
                    .contentTransition(.opacity)
            } minimal: {
                LiveCoverArtView(state: context.state, size: 20, cornerRadius: 5)
            }
            .keylineTint(expandedAccent(for: context.state).opacity(0.55))
            .widgetURL(YinqiLiveActivityConstants.deepLinkURL)
        }
        .supplementalActivityFamilies([.small])
    }

    private func expandedAccent(for state: YinqiLiveActivityAttributes.ContentState) -> Color {
        Color(
            red: min(1.0, max(0.58, state.primaryColor.r + 0.35)),
            green: min(1.0, max(0.58, state.primaryColor.g + 0.35)),
            blue: min(1.0, max(0.58, state.primaryColor.b + 0.35))
        )
    }
}

struct LiveCoverArtView: View {
    let state: YinqiLiveActivityAttributes.ContentState
    let size: CGFloat
    let cornerRadius: CGFloat

    var body: some View {
        Group {
            if let image = YinqiLiveActivityConstants.loadSharedCoverImage(version: state.coverVersion) {
                Image(uiImage: image)
                    .resizable()
                    .scaledToFill()
            } else {
                ZStack {
                    LinearGradient(
                        colors: [state.primaryColor.color, state.secondaryColor.color],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    )
                    Circle()
                        .fill(state.accentColor.color.opacity(0.5))
                        .frame(width: size * 0.4, height: size * 0.4)
                        .offset(x: size * 0.14, y: -size * 0.12)
                        .blur(radius: size * 0.06)
                }
            }
        }
        .id(state.coverVersion)
        .frame(width: size, height: size)
        .clipShape(.rect(cornerRadius: cornerRadius, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                .strokeBorder(.white.opacity(0.16), lineWidth: 0.5)
        )
    }
}

struct LiveProgressBar: View {
    let state: YinqiLiveActivityAttributes.ContentState

    var body: some View {
        if let range = state.liveTimerRange {
            ProgressView(timerInterval: range, countsDown: false) {
                EmptyView()
            } currentValueLabel: {
                EmptyView()
            }
            .progressViewStyle(.linear)
            .tint(.white.opacity(0.88))
            .scaleEffect(x: 1, y: 0.6, anchor: .center)
            .frame(height: 3.5)
        } else {
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(.white.opacity(0.20))
                    Capsule()
                        .fill(.white.opacity(0.84))
                        .frame(width: max(0, geo.size.width * state.staticProgress))
                }
            }
            .frame(height: 3)
        }
    }
}
