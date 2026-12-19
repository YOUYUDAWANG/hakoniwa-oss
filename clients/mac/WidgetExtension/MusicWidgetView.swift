import AppKit
import SwiftUI
import WidgetKit

struct HakoniwaMusicEntry: TimelineEntry {
    let date: Date
    let snapshot: MusicWidgetSnapshot
    let coverImage: NSImage?
}

struct HakoniwaMusicProvider: TimelineProvider {
    func placeholder(in context: Context) -> HakoniwaMusicEntry {
        HakoniwaMusicEntry(date: Date(), snapshot: .placeholder, coverImage: nil)
    }

    func getSnapshot(in context: Context, completion: @escaping (HakoniwaMusicEntry) -> Void) {
        if context.isPreview {
            let snap = MusicWidgetStore.shared.loadSnapshot()
            if snap.hasSong {
                let img = MusicWidgetStore.shared.loadCoverData(filename: snap.coverFilename).flatMap(NSImage.init(data:))
                completion(HakoniwaMusicEntry(date: Date(), snapshot: snap, coverImage: img))
            } else {
                completion(HakoniwaMusicEntry(date: Date(), snapshot: .placeholder, coverImage: nil))
            }
            return
        }
        completion(loadLiveEntry())
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<HakoniwaMusicEntry>) -> Void) {
        let entry = loadLiveEntry()
        // 播放态由 ProgressView(timerInterval:) 原生推进，歌曲结束时再补一次校正；平时不空转刷新。
        let policy: TimelineReloadPolicy
        if entry.snapshot.effectivePlaying, entry.snapshot.duration > 1 {
            let remaining = max(15, entry.snapshot.duration - entry.snapshot.estimatedCurrentTime(at: entry.date) + 2)
            policy = .after(entry.date.addingTimeInterval(min(remaining, 15 * 60)))
        } else {
            policy = .never
        }
        completion(Timeline(entries: [entry], policy: policy))
    }

    private func loadLiveEntry() -> HakoniwaMusicEntry {
        let snap = MusicWidgetStore.shared.loadSnapshot()
        let img = snap.hasSong
            ? MusicWidgetStore.shared.loadCoverData(filename: snap.coverFilename).flatMap(NSImage.init(data:))
            : nil
        return HakoniwaMusicEntry(date: Date(), snapshot: snap, coverImage: img)
    }
}

struct HakoniwaMusicWidgetView: View {
    let entry: HakoniwaMusicEntry
    var familyOverride: WidgetFamily? = nil
    var renderingModeOverride: WidgetRenderingMode? = nil

    @Environment(\.widgetFamily) private var envFamily
    @Environment(\.widgetRenderingMode) private var envRenderingMode
    @Environment(\.colorScheme) private var colorScheme

    private var family: WidgetFamily { familyOverride ?? envFamily }
    private var renderingMode: WidgetRenderingMode { renderingModeOverride ?? envRenderingMode }
    private var isAccented: Bool { renderingMode == .accented }
    private var snap: MusicWidgetSnapshot { entry.snapshot }

    // 箱庭琥珀金（唯一强调色，与新空间和音栖一致）
    private let amber = Color(red: 0.941, green: 0.682, blue: 0.322)
    private let amberInk = Color(red: 0.145, green: 0.094, blue: 0.039)
    private let warmBlackTop = Color(red: 0.118, green: 0.102, blue: 0.090)
    private let warmBlackBottom = Color(red: 0.067, green: 0.063, blue: 0.059)
    private let warmPaperTop = Color(red: 0.980, green: 0.973, blue: 0.957)
    private let warmPaperBottom = Color(red: 0.949, green: 0.937, blue: 0.914)

    var body: some View {
        Group {
            if !snap.hasSong {
                idleView
            } else if family == .systemSmall {
                smallView
            } else {
                mediumView
            }
        }
        .widgetURL(URL(string: "yinqi://"))
        .containerBackground(for: .widget) {
            backgroundLayer
        }
    }

    // MARK: - 背景层（音栖封面柔焦铺满 / 空闲态暖黑或暖纸）

    @ViewBuilder
    var backgroundLayer: some View {
        if isAccented {
            Color.clear
        } else if !snap.hasSong {
            if colorScheme == .light {
                LinearGradient(colors: [warmPaperTop, warmPaperBottom], startPoint: .topLeading, endPoint: .bottomTrailing)
            } else {
                LinearGradient(colors: [warmBlackTop, warmBlackBottom], startPoint: .topLeading, endPoint: .bottomTrailing)
            }
        } else if family == .systemSmall, let img = entry.coverImage {
            GeometryReader { geo in
                ZStack {
                    Image(nsImage: img)
                        .resizable()
                        .scaledToFill()
                        .frame(width: geo.size.width, height: geo.size.height)
                        .clipped()
                    LinearGradient(
                        stops: [
                            .init(color: Color.black.opacity(0.08), location: 0.0),
                            .init(color: Color.black.opacity(0.24), location: 0.36),
                            .init(color: Color(red: 0.07, green: 0.06, blue: 0.055).opacity(0.84), location: 0.76),
                            .init(color: Color(red: 0.06, green: 0.055, blue: 0.05).opacity(0.94), location: 1.0),
                        ],
                        startPoint: .top,
                        endPoint: .bottom
                    )
                }
            }
        } else if let img = entry.coverImage {
            GeometryReader { geo in
                ZStack {
                    Image(nsImage: img)
                        .resizable()
                        .scaledToFill()
                        .frame(width: geo.size.width, height: geo.size.height)
                        .scaleEffect(1.22)
                        .blur(radius: 26)
                        .saturation(1.18)
                        .clipped()
                    LinearGradient(
                        stops: [
                            .init(color: Color(red: 0.075, green: 0.067, blue: 0.062).opacity(0.42), location: 0.0),
                            .init(color: Color(red: 0.070, green: 0.063, blue: 0.058).opacity(0.62), location: 0.55),
                            .init(color: Color(red: 0.058, green: 0.054, blue: 0.050).opacity(0.80), location: 1.0),
                        ],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    )
                }
            }
        } else {
            ZStack {
                LinearGradient(colors: [warmBlackTop, warmBlackBottom], startPoint: .topLeading, endPoint: .bottomTrailing)
                RadialGradient(
                    colors: [amber.opacity(0.20), Color.clear],
                    center: .topLeading,
                    startRadius: 8,
                    endRadius: 210
                )
            }
        }
    }

    // MARK: - 小号（systemSmall）：全出血封面 + 底部浮字与紧凑三键

    private var smallView: some View {
        VStack(alignment: .leading, spacing: 0) {
            if isAccented {
                HStack(alignment: .top) {
                    artworkView(size: 50, cornerRadius: 10)
                    Spacer(minLength: 6)
                    statusDot
                }
            } else {
                HStack {
                    statusDot
                    Spacer()
                }
            }

            Spacer(minLength: 6)

            Text(snap.title.isEmpty ? "未知曲目" : snap.title)
                .font(.system(size: 13.5, weight: .semibold))
                .tracking(-0.25)
                .foregroundStyle(Color.white.opacity(0.96))
                .lineLimit(1)
                .shadow(color: isAccented ? .clear : .black.opacity(0.45), radius: 3, y: 1)
                .widgetAccentable()

            if !snap.artist.isEmpty {
                Text(snap.artist)
                    .font(.system(size: 11, weight: .regular))
                    .foregroundStyle(Color.white.opacity(0.70))
                    .lineLimit(1)
                    .padding(.top, 1)
            }

            controlsRow(compact: true)
                .padding(.top, 9)
        }
        .padding(14)
    }

    // MARK: - 中号（systemMedium）：左大封面 + 右歌名/歌手/歌词/进度/三键

    private var mediumView: some View {
        HStack(spacing: 14) {
            artworkView(size: 142, cornerRadius: 12)

            VStack(alignment: .leading, spacing: 0) {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(snap.title.isEmpty ? "未知曲目" : snap.title)
                        .font(.system(size: 15.5, weight: .semibold))
                        .tracking(-0.32)
                        .foregroundStyle(Color.white.opacity(0.97))
                        .lineLimit(1)
                        .widgetAccentable()

                    Spacer(minLength: 4)
                    statusDot
                }

                if !snap.artist.isEmpty {
                    Text(snap.artist)
                        .font(.system(size: 12, weight: .regular))
                        .foregroundStyle(Color.white.opacity(0.70))
                        .lineLimit(1)
                        .padding(.top, 2)
                }

                if !snap.lyricLine.isEmpty {
                    Text(snap.lyricLine)
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(Color.white.opacity(0.58))
                        .lineLimit(1)
                        .padding(.top, 7)
                }

                Spacer(minLength: 8)

                progressSection
                    .padding(.bottom, 10)

                controlsRow(compact: false)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
        }
        .padding(14)
    }

    // MARK: - 空闲态（未播放）

    private var idleView: some View {
        let lightSurface = !isAccented && colorScheme == .light
        let primary = lightSurface ? Color(red: 0.11, green: 0.106, blue: 0.098) : Color.white.opacity(0.94)
        let secondary = lightSurface ? Color(red: 0.435, green: 0.416, blue: 0.384) : Color.white.opacity(0.58)
        let ringFill = lightSurface ? Color.black.opacity(0.06) : Color.white.opacity(0.10)

        return VStack(alignment: .leading, spacing: 0) {
            HStack {
                ZStack {
                    Circle()
                        .fill(ringFill)
                        .frame(width: 34, height: 34)
                    Image(systemName: "music.note")
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(isAccented ? Color.white : amber)
                        .widgetAccentable()
                }
                Spacer()
            }

            Spacer(minLength: 8)

            Text("箱庭听歌")
                .font(.system(size: family == .systemSmall ? 14.5 : 16, weight: .semibold))
                .tracking(-0.3)
                .foregroundStyle(primary)
                .widgetAccentable()

            HStack(spacing: 4) {
                Text("打开播放")
                    .font(.system(size: 11.5, weight: .regular))
                    .foregroundStyle(secondary)
                Image(systemName: "arrow.up.right")
                    .font(.system(size: 9.5, weight: .semibold))
                    .foregroundStyle(secondary)
            }
            .padding(.top, 2)
        }
        .padding(15)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
    }

    // MARK: - 原子部件

    @ViewBuilder
    private func artworkView(size: CGFloat, cornerRadius: CGFloat) -> some View {
        Group {
            if let img = entry.coverImage {
                if #available(macOS 15.0, *) {
                    Image(nsImage: img)
                        .resizable()
                        .widgetAccentedRenderingMode(.desaturated)
                        .scaledToFill()
                } else {
                    Image(nsImage: img)
                        .resizable()
                        .scaledToFill()
                }
            } else {
                ZStack {
                    LinearGradient(
                        colors: [Color(red: 0.24, green: 0.19, blue: 0.15), Color(red: 0.12, green: 0.10, blue: 0.09)],
                        startPoint: .topLeading,
                        endPoint: .bottomTrailing
                    )
                    Image(systemName: "music.note")
                        .font(.system(size: size * 0.30, weight: .medium))
                        .foregroundStyle(amber.opacity(0.85))
                }
            }
        }
        .frame(width: size, height: size)
        .clipShape(RoundedRectangle(cornerRadius: cornerRadius, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                .strokeBorder(Color.white.opacity(isAccented ? 0.22 : 0.14), lineWidth: 0.5)
        )
        .shadow(color: isAccented ? .clear : .black.opacity(0.32), radius: 10, x: 0, y: 5)
    }

    private var statusDot: some View {
        Circle()
            .fill(snap.effectivePlaying ? (isAccented ? Color.white : amber) : Color.white.opacity(0.34))
            .frame(width: 6, height: 6)
            .widgetAccentable()
    }

    @ViewBuilder
    private var progressSection: some View {
        VStack(spacing: 4) {
            if let interval = snap.liveTimerInterval(at: entry.date) {
                ProgressView(timerInterval: interval, countsDown: false) {
                    EmptyView()
                } currentValueLabel: {
                    EmptyView()
                }
                .progressViewStyle(.linear)
                .controlSize(.mini)
                .tint(isAccented ? Color.white : amber)
                .widgetAccentable()
            } else {
                GeometryReader { geo in
                    let frac = snap.progressFraction(at: entry.date)
                    ZStack(alignment: .leading) {
                        Capsule()
                            .fill(Color.white.opacity(0.20))
                        Capsule()
                            .fill(isAccented ? Color.white.opacity(0.84) : amber)
                            .frame(width: max(0, geo.size.width * frac))
                            .widgetAccentable()
                    }
                }
                .frame(height: 3.5)
            }

            if snap.duration > 1 {
                HStack {
                    if let interval = snap.liveTimerInterval(at: entry.date) {
                        Text(timerInterval: interval, pauseTime: nil, countsDown: false, showsHours: false)
                            .font(.system(size: 10, weight: .medium).monospacedDigit())
                            .foregroundStyle(Color.white.opacity(0.56))
                    } else {
                        Text(Self.formatMMSS(snap.estimatedCurrentTime(at: entry.date)))
                            .font(.system(size: 10, weight: .medium).monospacedDigit())
                            .foregroundStyle(Color.white.opacity(0.56))
                    }
                    Spacer()
                    Text(Self.formatMMSS(snap.duration))
                        .font(.system(size: 10, weight: .medium).monospacedDigit())
                        .foregroundStyle(Color.white.opacity(0.48))
                }
            }
        }
    }

    private func controlsRow(compact: Bool) -> some View {
        let playSize: CGFloat = compact ? 28 : 32
        let sideFont: CGFloat = compact ? 12.5 : 14
        let playFont: CGFloat = compact ? 12 : 13.5

        return HStack(spacing: compact ? 14 : 16) {
            Button(intent: HakoniwaMusicControlIntent(action: .previous)) {
                Image(systemName: "backward.fill")
                    .font(.system(size: sideFont, weight: .semibold))
                    .foregroundStyle(Color.white.opacity(snap.canPrevious ? 0.86 : 0.34))
                    .frame(width: compact ? 26 : 28, height: playSize, alignment: compact ? .center : .leading)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(!snap.canPrevious)

            Button(intent: HakoniwaMusicControlIntent(action: .toggle)) {
                ZStack {
                    Circle()
                        .fill(isAccented ? Color.white.opacity(0.24) : amber)
                        .frame(width: playSize, height: playSize)
                    Image(systemName: snap.effectivePlaying ? "pause.fill" : "play.fill")
                        .font(.system(size: playFont, weight: .bold))
                        .foregroundStyle(isAccented ? Color.white : amberInk)
                        .offset(x: snap.effectivePlaying ? 0 : 0.8)
                }
                .contentShape(Circle())
            }
            .buttonStyle(.plain)
            .widgetAccentable()

            Button(intent: HakoniwaMusicControlIntent(action: .next)) {
                Image(systemName: "forward.fill")
                    .font(.system(size: sideFont, weight: .semibold))
                    .foregroundStyle(Color.white.opacity(snap.canNext ? 0.86 : 0.34))
                    .frame(width: compact ? 26 : 28, height: playSize)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(!snap.canNext)

            if !compact {
                Spacer(minLength: 0)
            }
        }
        .frame(maxWidth: .infinity, alignment: compact ? .center : .leading)
    }

    private static func formatMMSS(_ seconds: Double) -> String {
        guard seconds.isFinite && seconds >= 0 else { return "0:00" }
        let s = Int(seconds.rounded(.down))
        return String(format: "%d:%02d", s / 60, s % 60)
    }
}
