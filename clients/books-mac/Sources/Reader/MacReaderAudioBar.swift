import SwiftUI

/// 轻盈悬浮胶囊迷你听读条（展开台本舞台时自动隐藏；点封面/台词区直达音栖风全屏台本，播放键为唯一视觉重心）。
struct MacReaderAudioBar: View {
    @Environment(ShuxiModel.self) private var life
    @State private var showingVoices = false

    private var player: BookTTSPlayer { life.books.ttsPlayer }

    var body: some View {
        if player.isActive, !player.isDramaStagePresented, let book = player.activeBook {
            HStack(spacing: 12) {
                Button {
                    withAnimation(.easeOut(duration: 0.2)) {
                        player.presentDramaStage()
                    }
                } label: {
                    HStack(spacing: 10) {
                        Group {
                            if let art = player.activeBookArtwork {
                                Image(nsImage: art)
                                    .resizable()
                                    .scaledToFill()
                            } else {
                                MacBookCover(book: book)
                            }
                        }
                        .frame(width: 26, height: 36)
                        .clipShape(RoundedRectangle(cornerRadius: 5, style: .continuous))

                        VStack(alignment: .leading, spacing: 2) {
                            HStack(spacing: 5) {
                                Image(systemName: "waveform")
                                    .font(.system(size: 10, weight: .semibold))
                                    .foregroundStyle(MacShuxiTheme.accentAdaptive)
                                    .symbolEffect(.variableColor.iterative, isActive: player.isPlaying)
                                if let sent = player.currentSentence {
                                    let spk = player.speakerName(for: sent)
                                    if (player.multiVoice || player.dualVoice) && spk != "旁白" {
                                        Text("\(spk) ·")
                                            .font(.system(size: 11.5, weight: .semibold))
                                            .foregroundStyle(MacShuxiTheme.accentAdaptive)
                                    }
                                }
                                Text(book.displayTitle)
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(MacShuxiTheme.label)
                                    .lineLimit(1)
                                if !player.activeChapterTitle.isEmpty {
                                    Text("· \(player.activeChapterTitle)")
                                        .font(.system(size: 11))
                                        .foregroundStyle(MacShuxiTheme.labelTertiary)
                                        .lineLimit(1)
                                }
                            }
                            Text(player.currentSentence?.text ?? player.statusMessage ?? "准备朗读…")
                                .font(.system(size: 12, design: .serif))
                                .foregroundStyle(MacShuxiTheme.labelSecondary)
                                .lineLimit(1)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("展开全屏广播剧台本舞台（⌘⇧L）")

                HStack(spacing: 6) {
                    Button { player.previousSentence() } label: {
                        Image(systemName: "backward.end.fill")
                            .font(.system(size: 12))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                            .frame(width: 26, height: 26)
                    }
                    .buttonStyle(.plain)
                    .help("上一句")

                    Button { player.togglePlayPause() } label: {
                        ZStack {
                            Circle()
                                .fill(MacShuxiTheme.accentAdaptive)
                                .frame(width: 32, height: 32)
                            if player.isBuffering {
                                ProgressView().controlSize(.mini).tint(.white)
                            } else {
                                Image(systemName: player.isPlaying ? "pause.fill" : "play.fill")
                                    .font(.system(size: 12.5, weight: .semibold))
                                    .foregroundStyle(.white)
                                    .offset(x: player.isPlaying ? 0 : 0.8)
                            }
                        }
                    }
                    .buttonStyle(MacShuxiPressStyle())
                    .help(player.isPlaying ? "暂停听读" : "继续听读")

                    Button { player.nextSentence() } label: {
                        Image(systemName: "forward.end.fill")
                            .font(.system(size: 12))
                            .foregroundStyle(MacShuxiTheme.labelSecondary)
                            .frame(width: 26, height: 26)
                    }
                    .buttonStyle(.plain)
                    .help("下一句")
                }

                Button {
                    showingVoices = true
                } label: {
                    Image(systemName: "theatermasks")
                        .font(.system(size: 12.5))
                        .foregroundStyle(MacShuxiTheme.labelSecondary)
                        .frame(width: 26, height: 26)
                }
                .buttonStyle(.plain)
                .help("角色与音色")

                Button {
                    player.stop()
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(MacShuxiTheme.labelTertiary)
                        .frame(width: 24, height: 24)
                }
                .buttonStyle(.plain)
                .help("结束听读")
            }
            .padding(.leading, 14)
            .padding(.trailing, 12)
            .padding(.vertical, 8)
            .background(.ultraThinMaterial, in: Capsule())
            .overlay {
                Capsule()
                    .strokeBorder(MacShuxiTheme.hairline, lineWidth: 0.6)
            }
            .shadow(color: .black.opacity(0.14), radius: 16, x: 0, y: 6)
            .frame(maxWidth: 680)
            .padding(.horizontal, 24)
            .padding(.bottom, 14)
            .sheet(isPresented: $showingVoices) {
                MacTTSCastAndVoicesSheet(player: player)
            }
        }
    }
}
