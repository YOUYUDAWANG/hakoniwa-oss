import NukeUI
import SwiftUI

extension Notification.Name {
    static let macCreateArt = Notification.Name("MacCreateArt")
}

/// Clean wrapping chip flow layout for tag pickers and frameless drawer rows.
struct MacWrapChipLayout: Layout {
    var horizontalSpacing: CGFloat = 7
    var verticalSpacing: CGFloat = 7

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxWidth = proposal.width ?? 520
        var x: CGFloat = 0
        var y: CGFloat = 0
        var rowHeight: CGFloat = 0
        for view in subviews {
            let size = view.sizeThatFits(.unspecified)
            if x > 0 && x + size.width > maxWidth {
                x = 0
                y += rowHeight + verticalSpacing
                rowHeight = 0
            }
            rowHeight = max(rowHeight, size.height)
            x += size.width + horizontalSpacing
        }
        return CGSize(width: maxWidth, height: y + rowHeight)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var x = bounds.minX
        var y = bounds.minY
        var rowHeight: CGFloat = 0
        for view in subviews {
            let size = view.sizeThatFits(.unspecified)
            if x > bounds.minX && x + size.width > bounds.maxX {
                x = bounds.minX
                y += rowHeight + verticalSpacing
                rowHeight = 0
            }
            view.place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(size))
            rowHeight = max(rowHeight, size.height)
            x += size.width + horizontalSpacing
        }
    }
}

/// Streamlined Hakoniwa-style creation sheet used when drawing for a non-playing track
/// (from Library context menu or Gallery). Uses the exact same `MacArtDrawDrawer` experience:
/// zero 5-tab legacy form, zero confirmation alert, non-blocking queue, full 模式/角色/画风/造型 parity.
struct MacArtStudio: View {
    let store: YinqiStore
    let song: Song
    var source: SongArtImage? = nil
    @Environment(\.dismiss) private var dismiss
    @State private var escapeStepToken = 0

    private var inheritedStyle: (key: String, label: String)? {
        guard let source, let key = source.styleKey, !key.isEmpty else { return nil }
        let label = source.styleLabel ?? SongArtStyleFamily.label(forKey: key, in: store.songArtSettings?.styleCatalog ?? [])
        return (key, label)
    }

    private var works: [SongArtImage] {
        guard store.currentSongArtSongID == song.id else { return [] }
        return store.songArtImages(forLandscape: true)
    }

    static func direction(_ shot: SongArtShotChip, focus: String, note: String) -> String {
        "分镜镜头：\(shot.label)；画面聚焦：\(focus)。" + note
    }

    var body: some View {
        ZStack {
            // Subtle dark ambient backdrop with song cover context
            Color(red: 18 / 255, green: 17 / 255, blue: 16 / 255)
                .ignoresSafeArea()

            VStack(alignment: .leading, spacing: 14) {
                HStack(spacing: 12) {
                    CoverView(
                        coverID: song.resolvedCoverID,
                        pipeline: store.library.imagePipeline,
                        http: store.library.http,
                        size: 40,
                        cornerRadius: 8,
                        requestPixelSize: 128
                    )
                    VStack(alignment: .leading, spacing: 2) {
                        Text(song.title)
                            .font(.system(size: 14.5, weight: .bold))
                            .foregroundStyle(MacArtFloatTokens.ink)
                            .lineLimit(1)
                        Text(song.artist)
                            .font(.system(size: 12))
                            .foregroundStyle(MacArtFloatTokens.ink.opacity(0.62))
                            .lineLimit(1)
                    }
                    Spacer()
                }
                .padding(.horizontal, 22)
                .padding(.top, 18)

                MacArtDrawDrawer(
                    store: store,
                    song: song,
                    works: works,
                    inheritedStyle: inheritedStyle,
                    initialSection: .main,
                    expandQueueOnAppear: false,
                    escapeStepToken: escapeStepToken,
                    onOpenRulesDone: nil,
                    onDismiss: { dismiss() }
                )
                .padding(.horizontal, 12)
                .padding(.bottom, 14)
            }
        }
        .frame(width: 548)
        .environment(\.colorScheme, .dark)
        .task(id: song.id) {
            await store.refreshSongArtQueue(for: song)
        }
        .onExitCommand { escapeStepToken &+= 1 }
    }
}
