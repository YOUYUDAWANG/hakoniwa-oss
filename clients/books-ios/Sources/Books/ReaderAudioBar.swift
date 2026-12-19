import SwiftUI

/// EPUB 和 PDF 共用同一套听书控制。翻离朗读位置后仍保留播放键和两个定位方向。
struct ReaderAudioBar: View {
    static let height: CGFloat = 48
    let player: BookTTSPlayer
    let ink: Color
    let paper: Color
    let fromPage: () -> Void
    let returnToSpeech: () -> Void
    let showTranscript: () -> Void
    let voices: () -> Void

    var body: some View {
        HStack(spacing: 0) {
            if player.userTurnedAway {
                Button(action: returnToSpeech) {
                    Label("回朗读处", systemImage: "location.fill")
                        .frame(minHeight: 44).contentShape(Rectangle())
                }
                .accessibilityIdentifier("reader.return")
                Divider().frame(height: 15).padding(.horizontal, 10)
                Button(action: fromPage) {
                    Text("本页续读").frame(minHeight: 44).contentShape(Rectangle())
                }
                .accessibilityIdentifier("reader.follow")
            } else {
                Button(action: showTranscript) {
                    Label("台本", systemImage: "waveform")
                        .frame(minHeight: 44).contentShape(Rectangle())
                }
                .accessibilityIdentifier("reader.transcript")
            }
            Spacer(minLength: 0)
            if !player.userTurnedAway {
                icon("上一句", "backward.end.fill", player.prevSentence)
            }
            Button(action: player.togglePlayPause) {
                ZStack {
                    Circle().fill(ink).frame(width: 34, height: 34)
                    if player.isBuffering {
                        ProgressView().controlSize(.small).tint(paper)
                    } else {
                        Image(systemName: player.isPlaying ? "pause.fill" : "play.fill")
                            .foregroundStyle(paper)
                    }
                }
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
            }
            .accessibilityLabel(player.isPlaying ? "暂停" : "播放")
            if !player.userTurnedAway {
                icon("下一句", "forward.end.fill", player.nextSentence)
            }
            Spacer(minLength: 0)
            Menu {
                if player.userTurnedAway {
                    Button("台本", systemImage: "waveform", action: showTranscript)
                    Button("上一句", systemImage: "backward.end.fill", action: player.prevSentence)
                    Button("下一句", systemImage: "forward.end.fill", action: player.nextSentence)
                }
                Button("角色与声优", systemImage: "theatermasks", action: voices)
                Button("停止听书", systemImage: "stop.fill", action: player.stop)
            } label: {
                Image(systemName: "ellipsis").frame(width: 44, height: 44).contentShape(Rectangle())
            }.accessibilityLabel("听书选项")
        }
        .font(.subheadline.weight(.semibold))
        .lineLimit(1)
        .minimumScaleFactor(0.8)
        .foregroundStyle(ink)
        .buttonStyle(.plain)
        .padding(.leading, 16)
        .padding(.trailing, 8)
        .frame(minHeight: Self.height)
        .shuxiGlassCapsule()
    }

    private func icon(_ label: String, _ image: String, _ action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: image)
                .font(.body)
                .frame(width: 44, height: 44)
                .contentShape(Rectangle())
        }.accessibilityLabel(label)
    }
}
