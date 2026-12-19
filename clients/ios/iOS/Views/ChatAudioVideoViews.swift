import AVFoundation
import AVKit
import ImageIO
import QuickLook
import SwiftUI
import UIKit

/// 原生 ImageIO 动图承载视图：不引入第三方库，离开屏幕自动释放帧定时器。
struct AnimatedGIFImageView: UIViewRepresentable {
    let data: Data

    final class GIFContainerView: UIView {
        let imageView = UIImageView()
        var stopBlock: (() -> Void)?

        override init(frame: CGRect) {
            super.init(frame: frame)
            imageView.contentMode = .scaleAspectFit
            imageView.clipsToBounds = true
            imageView.translatesAutoresizingMaskIntoConstraints = false
            addSubview(imageView)
            NSLayoutConstraint.activate([
                imageView.leadingAnchor.constraint(equalTo: leadingAnchor),
                imageView.trailingAnchor.constraint(equalTo: trailingAnchor),
                imageView.topAnchor.constraint(equalTo: topAnchor),
                imageView.bottomAnchor.constraint(equalTo: bottomAnchor),
            ])
        }

        required init?(coder: NSCoder) { nil }
        deinit { stopBlock?() }
    }

    func makeUIView(context: Context) -> GIFContainerView {
        let view = GIFContainerView()
        startAnimation(in: view)
        return view
    }

    func updateUIView(_ uiView: GIFContainerView, context: Context) {}

    static func dismantleUIView(_ uiView: GIFContainerView, coordinator: ()) {
        uiView.stopBlock?()
        uiView.stopBlock = nil
    }

    private func startAnimation(in container: GIFContainerView) {
        container.stopBlock?()
        var stopped = false
        container.stopBlock = { stopped = true }
        CGAnimateImageDataWithBlock(data as CFData, nil) { [weak container] _, cgImage, stop in
            if stopped || container == nil {
                stop.pointee = true
                return
            }
            container?.imageView.image = UIImage(cgImage: cgImage)
        }
    }
}

/// 对话内联音频播放条：支持静音开关下正常外放、进度显示、时长等宽数字与一键分享/预览。
struct HakoniwaAudioPlayerCard: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette

    let path: String
    let title: String

    @State private var player: AVAudioPlayer?
    @State private var isPlaying = false
    @State private var isLoading = false
    @State private var currentTime: TimeInterval = 0
    @State private var duration: TimeInterval = 0
    @State private var errorHint: String?
    @State private var cachedAudioURL: URL?
    @State private var previewURL: URL?
    @State private var progressTask: Task<Void, Never>?

    var body: some View {
        HStack(spacing: 10) {
            Button {
                togglePlayback()
            } label: {
                ZStack {
                    Circle()
                        .fill(palette.accent)
                        .frame(width: 36, height: 36)
                    if isLoading {
                        ProgressView()
                            .controlSize(.small)
                            .tint(palette.accentInk)
                    } else {
                        Image(systemName: isPlaying ? "pause.fill" : "play.fill")
                            .font(.system(size: 13.5, weight: .bold))
                            .foregroundStyle(palette.accentInk)
                            .offset(x: isPlaying ? 0 : 1)
                    }
                }
                .frame(width: 40, height: 40)
                .contentShape(Rectangle())
            }
            .buttonStyle(HakoniwaPressStyle())
            .accessibilityLabel(isPlaying ? "暂停音频" : "播放音频")

            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 6) {
                    Text(title.isEmpty ? "语音音频" : title)
                        .hkFont(13.5, .semibold)
                        .foregroundStyle(palette.inkPrimary)
                        .lineLimit(1)
                    Spacer(minLength: 4)
                    Text(timeText)
                        .hkFont(11.5, .medium, mono: true)
                        .foregroundStyle(palette.inkMuted)
                }

                GeometryReader { geo in
                    let pct = duration > 0 ? min(1, max(0, currentTime / duration)) : 0
                    ZStack(alignment: .leading) {
                        Capsule().fill(palette.surfaceMuted).frame(height: 4)
                        Capsule().fill(palette.accent)
                            .frame(width: max(4, geo.size.width * pct), height: 4)
                    }
                }
                .frame(height: 4)

                if let errorHint {
                    Text(errorHint)
                        .hkFont(11.5)
                        .foregroundStyle(palette.coral)
                        .lineLimit(1)
                }
            }

            if let cachedAudioURL {
                Button {
                    previewURL = cachedAudioURL
                } label: {
                    Image(systemName: "square.and.arrow.up")
                        .hkFont(13, .medium)
                        .foregroundStyle(palette.inkSecondary)
                        .frame(width: 32, height: 36)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("导出或预览音频")
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .frame(maxWidth: 286)
        .background(palette.surface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(palette.divider, lineWidth: 0.75)
        )
        .quickLookPreview($previewURL)
        .onDisappear {
            stopAudio()
        }
    }

    private var timeText: String {
        if duration > 0 {
            return "\(Self.mmss(currentTime)) / \(Self.mmss(duration))"
        }
        return "音频"
    }

    private func togglePlayback() {
        HibiHaptics.light()
        if let player {
            if player.isPlaying {
                player.pause()
                isPlaying = false
                progressTask?.cancel()
            } else {
                try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .default)
                try? AVAudioSession.sharedInstance().setActive(true)
                player.play()
                isPlaying = true
                startTicker()
            }
            return
        }
        guard !isLoading else { return }
        isLoading = true
        errorHint = nil
        Task {
            guard let media = await life.fetchOwnMedia(path) else {
                isLoading = false
                errorHint = "音频读取失败"
                return
            }
            let ext = Self.audioExtension(mime: media.mime, name: title)
            let fileURL = FileManager.default.temporaryDirectory
                .appendingPathComponent("箱庭音频-\(abs(path.hashValue)).\(ext)")
            try? media.data.write(to: fileURL, options: .atomic)
            cachedAudioURL = fileURL
            do {
                try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .default)
                try? AVAudioSession.sharedInstance().setActive(true)
                let av = try AVAudioPlayer(contentsOf: fileURL)
                av.prepareToPlay()
                duration = av.duration
                av.play()
                player = av
                isLoading = false
                isPlaying = true
                startTicker()
            } catch {
                isLoading = false
                errorHint = "不支持的音频格式"
            }
        }
    }

    private func startTicker() {
        progressTask?.cancel()
        progressTask = Task { @MainActor in
            while !Task.isCancelled, let p = player {
                currentTime = p.currentTime
                if !p.isPlaying {
                    isPlaying = false
                    if p.currentTime >= max(0, p.duration - 0.12) {
                        currentTime = 0
                    }
                    break
                }
                try? await Task.sleep(for: .milliseconds(150))
            }
        }
    }

    private func stopAudio() {
        progressTask?.cancel()
        progressTask = nil
        player?.stop()
        isPlaying = false
    }

    private static func mmss(_ sec: TimeInterval) -> String {
        let s = max(0, Int(sec.rounded()))
        return String(format: "%d:%02d", s / 60, s % 60)
    }

    private static func audioExtension(mime: String, name: String) -> String {
        let ext = (name as NSString).pathExtension.lowercased()
        if !ext.isEmpty { return ext }
        if mime.contains("wav") { return "wav" }
        if mime.contains("mp4") || mime.contains("m4a") { return "m4a" }
        if mime.contains("aac") { return "aac" }
        if mime.contains("ogg") { return "ogg" }
        return "mp3"
    }
}

/// 对话内联与全屏原生视频播放器：基于 AVURLAsset 带鉴权头 + 后端 HTTP Range 206 流式即点即播（不支援 Range 的格式自动回落本地缓存）。
struct HakoniwaVideoPlayerCard: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette

    let path: String
    let title: String

    @State private var player: AVPlayer?
    @State private var loading = true
    @State private var failed = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Group {
                if let player {
                    VideoPlayer(player: player)
                        .frame(maxWidth: 288, minHeight: 172, maxHeight: 236)
                        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 14, style: .continuous)
                                .strokeBorder(palette.divider, lineWidth: 0.75)
                        )
                } else if failed {
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .fill(palette.surface)
                        .frame(width: 220, height: 126)
                        .overlay {
                            VStack(spacing: 4) {
                                Image(systemName: "video.slash")
                                    .hkFont(18)
                                    .foregroundStyle(palette.inkMuted)
                                Text("视频暂时无法播放")
                                    .hkFont(12)
                                    .foregroundStyle(palette.inkMuted)
                            }
                        }
                } else {
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .fill(palette.surface)
                        .frame(width: 240, height: 144)
                        .overlay(ProgressView().tint(palette.inkMuted))
                }
            }

            if !title.isEmpty && title != "视频" {
                Text(title)
                    .hkFont(12, .medium)
                    .foregroundStyle(palette.inkMuted)
                    .lineLimit(1)
            }
        }
        .task(id: path) {
            await prepareVideo()
        }
        .onDisappear {
            player?.pause()
        }
    }

    private func prepareVideo() async {
        loading = true
        failed = false
        try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .moviePlayback)
        if let stream = life.authenticatedMediaStreamTarget(path) {
            let asset = AVURLAsset(url: stream.url, options: ["AVURLAssetHTTPHeaderFieldsKey": stream.headers])
            let playable = (try? await asset.load(.isPlayable)) ?? false
            if playable {
                player = AVPlayer(playerItem: AVPlayerItem(asset: asset))
                loading = false
                return
            }
        }
        // 兜底：下载到本地临时文件再交 AVPlayer 播放
        guard let media = await life.fetchOwnMedia(path) else {
            loading = false
            failed = true
            return
        }
        let ext: String = {
            let nameExt = (title as NSString).pathExtension.lowercased()
            if !nameExt.isEmpty { return nameExt }
            if media.mime.contains("quicktime") { return "mov" }
            if media.mime.contains("webm") { return "webm" }
            return "mp4"
        }()
        let localURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("箱庭视频-\(abs(path.hashValue)).\(ext)")
        do {
            try media.data.write(to: localURL, options: .atomic)
            player = AVPlayer(url: localURL)
            loading = false
        } catch {
            loading = false
            failed = true
        }
    }
}

/// 每份预览独占临时目录；展示名不是文件身份。关闭预览或移除气泡后释放。
final class ChatDocumentPreview {
    let url: URL
    private let directory: URL

    init(data: Data, name: String, mime: String, root: URL = FileManager.default.temporaryDirectory) throws {
        let sanitized = name.replacingOccurrences(of: "/", with: "_")
        let safeName = ["", ".", ".."].contains(sanitized) || sanitized.contains("\0") ? "附件" : sanitized
        let fallback = mime == "application/pdf" ? ".pdf" : ".txt"
        let fileName = safeName.contains(".") ? safeName : safeName + fallback
        directory = root.appendingPathComponent(UUID().uuidString, isDirectory: true)
        url = directory.appendingPathComponent(fileName)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false)
        do {
            try data.write(to: url, options: .atomic)
        } catch {
            try? FileManager.default.removeItem(at: directory)
            throw error
        }
    }

    deinit { try? FileManager.default.removeItem(at: directory) }
}

/// 智能文件/无后缀 `/api/chat/files/<id>` 附件卡：若响应真实 MIME 是图片/音频/视频则自动升级为内联媒体，否则点按调用系统 QuickLook 全屏预览。
struct HakoniwaSmartFileCard: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette

    let path: String
    let name: String
    let knownMime: String

    @State private var upgradedKind: ChatMessage.MediaAttachment.Kind?
    @State private var downloading = false
    @State private var errorHint: String?
    @State private var preview: ChatDocumentPreview?

    var body: some View {
        Group {
            if upgradedKind == .image {
                HakoniwaChatImageView(path: path, label: name)
            } else if upgradedKind == .audio {
                HakoniwaAudioPlayerCard(path: path, title: name)
            } else if upgradedKind == .video {
                HakoniwaVideoPlayerCard(path: path, title: name)
            } else {
                Button {
                    openOrUpgrade()
                } label: {
                    HStack(spacing: 8) {
                        if downloading {
                            ProgressView().controlSize(.small).tint(palette.accentText)
                        } else {
                            Image(systemName: iconName)
                                .hkFont(14, .semibold)
                                .foregroundStyle(palette.accentText)
                        }
                        VStack(alignment: .leading, spacing: 2) {
                            Text(name.isEmpty ? "查看文件" : name)
                                .hkFont(13.5, .medium)
                                .foregroundStyle(palette.inkPrimary)
                                .lineLimit(1)
                            if let errorHint {
                                Text(errorHint)
                                    .hkFont(11.5)
                                    .foregroundStyle(palette.coral)
                            }
                        }
                        Image(systemName: "arrow.up.forward.square")
                            .hkFont(12, .medium)
                            .foregroundStyle(palette.inkMuted)
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                    .background(palette.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 14, style: .continuous)
                            .strokeBorder(palette.divider, lineWidth: 0.75)
                    )
                }
                .buttonStyle(HakoniwaPressStyle())
            }
        }
        .quickLookPreview(Binding<URL?>(
            get: { preview?.url },
            set: { if $0 == nil { preview = nil } }
        ))
        .onAppear {
            let low = knownMime.lowercased()
            if low.hasPrefix("image/") { upgradedKind = .image }
            else if low.hasPrefix("audio/") { upgradedKind = .audio }
            else if low.hasPrefix("video/") { upgradedKind = .video }
        }
    }

    private var iconName: String {
        let ext = (name as NSString).pathExtension.lowercased()
        switch ext {
        case "pdf": return "doc.richtext"
        case "csv", "tsv", "xlsx": return "tablecells"
        case "zip": return "doc.zipper"
        default: return "doc.text"
        }
    }

    private func openOrUpgrade() {
        guard !downloading else { return }
        HibiHaptics.light()
        downloading = true
        errorHint = nil
        let epoch = life.authEpoch
        Task {
            let result = await life.fetchOwnMedia(path)
            downloading = false
            guard epoch == life.authEpoch else { return }
            guard let media = result else {
                errorHint = "文件读取失败"
                return
            }
            if media.mime.hasPrefix("image/") {
                upgradedKind = .image
                return
            }
            if media.mime.hasPrefix("audio/") {
                upgradedKind = .audio
                return
            }
            if media.mime.hasPrefix("video/") {
                upgradedKind = .video
                return
            }
            do {
                preview = try ChatDocumentPreview(data: media.data, name: name, mime: media.mime)
            } catch {
                preview = nil
                errorHint = "无法准备预览，请重试"
            }
        }
    }
}
