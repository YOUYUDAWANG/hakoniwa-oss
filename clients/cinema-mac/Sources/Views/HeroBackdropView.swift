import SwiftUI

/// 首页顶部焦点信息块（浮在全页 `CinemaBackdropStage` 之上，严格还原原版 `space-cinema.css` `.sp-cin-hero`）：
/// - 锁定最小高度，悬停切换片子时不抖动下方海报墙；
/// - Logo 大气舒展（最大高 106pt）带柔和投影，加载失败无闪回退大标题；
/// - 主播放键用箱庭暖琥珀色，其余采用 Liquid Glass 暖白胶囊。
struct HeroBackdropView: View {
    @Environment(CinemaStore.self) private var store
    let card: CinemaCard

    private static let finishFormatter: DateFormatter = {
        let df = DateFormatter()
        df.dateFormat = "HH:mm"
        return df
    }()

    private var primaryPlayLabel: String {
        if card.type == "Episode", let code = card.episodeCode {
            if card.progress.position > 10 {
                return "继续 \(code) · \(cinemaFmtTime(card.progress.position))"
            }
            return "播放 \(code)"
        }
        if card.progress.position > 10 {
            return "继续 \(cinemaFmtTime(card.progress.position))"
        }
        return "立即播放"
    }

    private var finishAtText: String? {
        let total: Double? = {
            if let d = card.progress.duration, d > 60 { return d }
            if let rt = card.runtime, rt > 60 { return Double(rt) }
            return nil
        }()
        guard let total else { return nil }
        let remain = max(60, total - (card.progress.played ? 0 : card.progress.position))
        return "预计 \(Self.finishFormatter.string(from: Date().addingTimeInterval(remain))) 看完"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Spacer(minLength: 0)

            // 剧集/电影官方 Logo 或大标题（Logo 404 时无缝回退大标题，绝不留白）
            CinemaLogoOrTitle(
                logoURL: card.logo,
                title: card.displayTitle,
                maxWidth: 420,
                maxHeight: 106,
                fontSize: 40
            )

            // 单集副标题（仅继续观看单集时展示）
            if card.type == "Episode" {
                HStack(spacing: 8) {
                    if let code = card.episodeCode {
                        Text(code)
                            .font(.system(size: 13.5, weight: .semibold, design: .monospaced))
                            .foregroundStyle(CinemaTheme.amberGlow)
                    }
                    if !card.name.isEmpty {
                        Text(card.name)
                            .font(.system(size: 14.5, weight: .medium))
                            .foregroundStyle(CinemaTheme.primary.opacity(0.88))
                            .lineLimit(1)
                    }
                    if let remain = card.remainText {
                        Text("· \(remain)")
                            .font(.system(size: 13, design: .monospaced))
                            .foregroundStyle(CinemaTheme.secondary)
                    }
                }
            } else {
                // 元信息行：年份 / 评分 / 流派 / 剩余集数
                HStack(spacing: 10) {
                    if let year = card.year {
                        Text(String(year))
                            .font(.system(size: 13.5, weight: .medium, design: .monospaced))
                            .foregroundStyle(CinemaTheme.secondary)
                    }
                    if let score = card.displayScore {
                        Text(score)
                            .font(.system(size: 13, weight: .medium, design: .monospaced))
                            .foregroundStyle(CinemaTheme.amberGlow)
                    }
                    if card.displayScore?.contains("豆瓣") != true {
                        DoubanLabel(id: card.imdbId, initial: card.douban, showVotes: false).font(.system(size: 13, weight: .medium))
                    }
                    if !card.genres.isEmpty {
                        Text(card.genres.prefix(3).joined(separator: " · "))
                            .font(.system(size: 13.5))
                            .foregroundStyle(CinemaTheme.secondary)
                    }
                    if let remain = card.remainText {
                        Text(remain)
                            .font(.system(size: 13, design: .monospaced))
                            .foregroundStyle(CinemaTheme.amberGlow)
                    } else if let unplayed = card.unplayed, unplayed > 0 {
                        Text("剩 \(unplayed) 集")
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(CinemaTheme.secondary)
                    }
                }
            }

            if !card.overview.isEmpty {
                Text(card.overview)
                    .font(.system(size: 14.5))
                    .lineSpacing(4)
                    .foregroundStyle(CinemaTheme.primary.opacity(0.84))
                    .lineLimit(2)
                    .frame(maxWidth: 580, alignment: .leading)
                    .shadow(color: .black.opacity(0.35), radius: 8, y: 1)
            }

            // 行动胶囊（箱庭琥珀播放主钮 + 详情与选集；悬停零文案突变零推挤，预计看完时刻低调静态呈现）
            HStack(spacing: 10) {
                Button {
                    store.playPrimary(card: card)
                } label: {
                    HStack(spacing: 7) {
                        Image(systemName: "play.fill")
                            .font(.system(size: 13))
                        Text(verbatim: primaryPlayLabel)
                            .font(.system(size: 14, weight: .semibold))
                            .monospacedDigit()
                    }
                    .foregroundStyle(.white)
                    .padding(.horizontal, 22)
                    .frame(minWidth: 140, minHeight: 40, maxHeight: 40)
                    .background(CinemaTheme.amber, in: Capsule())
                    .contentShape(Capsule())
                }
                .buttonStyle(CinemaTactileButtonStyle())
                .help(finishAtText ?? primaryPlayLabel)

                Button {
                    store.openDetail(itemID: card.detailTargetID)
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: "info.circle")
                            .font(.system(size: 13.5))
                        Text("详情与选集")
                            .font(.system(size: 13.5, weight: .medium))
                    }
                    .foregroundStyle(CinemaTheme.primary)
                    .padding(.horizontal, 18)
                    .frame(height: 40)
                    .cinemaNavGlassCapsule(interactive: true)
                }
                .buttonStyle(CinemaTactileButtonStyle())

                if let finishAtText {
                    Text(verbatim: finishAtText)
                        .font(.system(size: 12, weight: .medium, design: .monospaced))
                        .foregroundStyle(CinemaTheme.tertiary)
                        .padding(.leading, 4)
                }
            }
            .padding(.top, 6)
        }
        .frame(maxWidth: .infinity, minHeight: 330, maxHeight: 360, alignment: .bottomLeading)
        .padding(.horizontal, CinemaTheme.gutter)
        .padding(.top, 20)
        .padding(.bottom, 26)
    }
}
