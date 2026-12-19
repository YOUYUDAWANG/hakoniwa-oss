import SwiftUI

/// 海报墙空格 QuickLook 速览卡：无需进详情页，一按空格即看大剧照、双评分、剧情简介与秒播入口，再按空格或 Esc 瞬关。
struct CinemaQuickLookOverlay: View {
    @Environment(CinemaStore.self) private var store
    let card: CinemaCard

    var body: some View {
        ZStack {
            Color.black.opacity(0.62)
                .ignoresSafeArea()
                .onTapGesture { dismiss() }

            VStack(alignment: .leading, spacing: 0) {
                // 顶部宽屏剧照头
                ZStack(alignment: .bottomLeading) {
                    Color.clear
                        .frame(height: 290)
                        .overlay {
                            RemoteImage(
                                candidates: [card.backdrop, card.still, card.poster],
                                contentMode: .fill,
                                targetPixelSize: CGSize(width: 960, height: 540),
                                fallbackSymbol: "film",
                                highPriority: true
                            )
                            .equatable()
                        }
                        .clipped()
                        .overlay {
                            LinearGradient(
                                stops: [
                                    .init(color: .clear, location: 0.25),
                                    .init(color: CinemaTheme.surface.opacity(0.75), location: 0.78),
                                    .init(color: CinemaTheme.surface, location: 1.0),
                                ],
                                startPoint: .top,
                                endPoint: .bottom
                            )
                        }

                    VStack(alignment: .leading, spacing: 8) {
                        CinemaLogoOrTitle(
                            logoURL: card.logo,
                            title: card.displayTitle,
                            maxWidth: 360,
                            maxHeight: 68,
                            fontSize: 28
                        )
                        HStack(spacing: 10) {
                            if let year = card.year {
                                Text(String(year)).monospacedDigit()
                            }
                            if let score = card.displayScore {
                                Text(score).foregroundStyle(CinemaTheme.amberGlow).monospacedDigit()
                            }
                            if card.displayScore?.contains("豆瓣") != true {
                                DoubanLabel(id: card.imdbId, initial: card.douban, showVotes: false)
                            }
                            if !card.genres.isEmpty {
                                Text(card.genres.prefix(3).joined(separator: " · "))
                            }
                            if let rt = card.runtime, rt > 60 {
                                Text("\(rt / 60) 分钟").monospacedDigit()
                            }
                        }
                        .font(.system(size: 13, weight: .medium))
                        .foregroundStyle(CinemaTheme.secondary)
                    }
                    .padding(.horizontal, 24)
                    .padding(.bottom, 16)
                }

                // 下方简介与快捷动作
                VStack(alignment: .leading, spacing: 16) {
                    if !card.overview.isEmpty {
                        Text(card.overview)
                            .font(.system(size: 14))
                            .lineSpacing(4.5)
                            .foregroundStyle(CinemaTheme.primary.opacity(0.88))
                            .lineLimit(5)
                    }

                    HStack(spacing: 10) {
                        Button {
                            dismiss()
                            store.playPrimary(card: card)
                        } label: {
                            HStack(spacing: 6) {
                                Image(systemName: "play.fill").font(.system(size: 12))
                                Text(card.progress.position > 10 ? "继续 \(cinemaFmtTime(card.progress.position))" : "立即播放")
                                    .font(.system(size: 13.5, weight: .semibold))
                                    .monospacedDigit()
                            }
                            .foregroundStyle(.white)
                            .padding(.horizontal, 20)
                            .frame(height: 36)
                            .background(CinemaTheme.amber, in: Capsule())
                        }
                        .buttonStyle(CinemaTactileButtonStyle())

                        Button {
                            dismiss()
                            store.openDetail(itemID: card.detailTargetID)
                        } label: {
                            HStack(spacing: 5) {
                                Image(systemName: "info.circle").font(.system(size: 12.5))
                                Text("详情与选集").font(.system(size: 13, weight: .medium))
                            }
                            .foregroundStyle(CinemaTheme.primary)
                            .padding(.horizontal, 16)
                            .frame(height: 36)
                            .cinemaNavGlassCapsule(interactive: true)
                        }
                        .buttonStyle(CinemaTactileButtonStyle())

                        Button {
                            Task { await store.setPlayed(itemID: card.id, played: !card.progress.played) }
                            dismiss()
                        } label: {
                            HStack(spacing: 5) {
                                Image(systemName: card.progress.played ? "checkmark.circle.fill" : "checkmark.circle")
                                Text(card.progress.played ? "已看" : "标已看")
                            }
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(CinemaTheme.primary)
                            .padding(.horizontal, 14)
                            .frame(height: 36)
                            .cinemaNavGlassCapsule(interactive: true)
                        }
                        .buttonStyle(CinemaTactileButtonStyle())

                        Spacer()

                        Text("空格 / ESC 关闭")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(CinemaTheme.tertiary)
                    }
                }
                .padding(.horizontal, 24)
                .padding(.top, 14)
                .padding(.bottom, 22)
            }
            .frame(width: 660)
            .background {
                ZStack {
                    Rectangle().fill(.ultraThinMaterial)
                    CinemaTheme.canvas.opacity(0.62)
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .strokeBorder(Color.white.opacity(0.14), lineWidth: 0.8)
            )
            .shadow(color: .black.opacity(0.62), radius: 36, y: 18)
        }
    }

    private func dismiss() {
        withAnimation(.easeOut(duration: 0.14)) {
            store.quickLookCard = nil
        }
    }
}
