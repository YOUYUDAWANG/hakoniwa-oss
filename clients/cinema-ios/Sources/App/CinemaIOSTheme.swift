import SwiftUI

enum CinemaIOSTheme {
    static let canvas = Color(red: 0.071, green: 0.067, blue: 0.063)       // #121110
    static let surface = Color(red: 0.114, green: 0.110, blue: 0.102)      // #1D1C1A
    static let elevated = Color(red: 0.155, green: 0.149, blue: 0.141)     // #272624
    static let hairline = Color(red: 0.953, green: 0.941, blue: 0.918).opacity(0.11)

    static let primary = Color(red: 0.953, green: 0.941, blue: 0.918)      // #F3F0EA
    static let secondary = Color(red: 0.953, green: 0.941, blue: 0.918).opacity(0.68)
    static let tertiary = Color(red: 0.953, green: 0.941, blue: 0.918).opacity(0.46)

    static let amber = Color(red: 0.851, green: 0.525, blue: 0.196)        // #D98632
    static let amberGlow = Color(red: 0.910, green: 0.659, blue: 0.286)    // #E8A849
    static let doubanGreen = Color(red: 0.51, green: 0.86, blue: 0.64)
    static let emerald = Color(red: 0.35, green: 0.78, blue: 0.56)
    static let danger = Color(red: 0.92, green: 0.36, blue: 0.34)

    static let gutter: CGFloat = 16
}

func cinemaFmtTime(_ s: Double) -> String {
    let t = max(0, Int(s.rounded(.down)))
    let h = t / 3600, m = (t % 3600) / 60, r = t % 60
    return h > 0 ? String(format: "%d:%02d:%02d", h, m, r) : String(format: "%d:%02d", m, r)
}

extension View {
    @ViewBuilder
    func cinemaGlassCapsule(interactive: Bool = false) -> some View {
        if #available(iOS 26.0, *) {
            self.glassEffect(interactive ? .regular.interactive() : .regular, in: .capsule)
        } else {
            self
                .background(.ultraThinMaterial, in: Capsule())
                .overlay(Capsule().strokeBorder(CinemaIOSTheme.hairline, lineWidth: 0.6))
        }
    }

    @ViewBuilder
    func cinemaGlassCard(cornerRadius: CGFloat = 16) -> some View {
        if #available(iOS 26.0, *) {
            self.glassEffect(.regular, in: RoundedRectangle(cornerRadius: cornerRadius, style: .continuous))
        } else {
            self
                .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: cornerRadius, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                        .strokeBorder(CinemaIOSTheme.hairline, lineWidth: 0.6)
                )
        }
    }
}

struct CinemaIOSFlowLayout: Layout {
    var spacing: CGFloat = 8
    var lineSpacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let maxW = proposal.width ?? .infinity
        let childProposal = ProposedViewSize(width: maxW.isFinite ? maxW : nil, height: nil)
        var x: CGFloat = 0
        var y: CGFloat = 0
        var lineH: CGFloat = 0
        var totalW: CGFloat = 0
        for sub in subviews {
            let sz = sub.sizeThatFits(childProposal)
            if x > 0 && x + sz.width > maxW {
                x = 0
                y += lineH + lineSpacing
                lineH = 0
            }
            lineH = max(lineH, sz.height)
            x += sz.width + spacing
            totalW = max(totalW, x - spacing)
        }
        return CGSize(width: min(maxW, totalW), height: y + lineH)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let childProposal = ProposedViewSize(width: bounds.width, height: nil)
        var x = bounds.minX
        var y = bounds.minY
        var lineH: CGFloat = 0
        for sub in subviews {
            let sz = sub.sizeThatFits(childProposal)
            if x > bounds.minX && x + sz.width > bounds.maxX + 0.5 {
                x = bounds.minX
                y += lineH + lineSpacing
                lineH = 0
            }
            sub.place(at: CGPoint(x: x, y: y), anchor: .topLeading, proposal: ProposedViewSize(sz))
            lineH = max(lineH, sz.height)
            x += sz.width + spacing
        }
    }
}

struct CinemaIOSSpecBadge: View {
    enum Style { case solid, outlined, accent }
    let text: String
    var style: Style = .solid

    var body: some View {
        Text(verbatim: text)
            .font(.system(size: 10.5, weight: style == .outlined ? .medium : .semibold, design: .monospaced))
            .foregroundStyle(fg)
            .padding(.horizontal, 6.5)
            .padding(.vertical, 2.5)
            .background(bg, in: RoundedRectangle(cornerRadius: 4.5, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 4.5, style: .continuous)
                    .strokeBorder(border, lineWidth: 0.65)
            )
    }

    private var fg: Color {
        switch style {
        case .solid: return CinemaIOSTheme.primary.opacity(0.84)
        case .outlined: return CinemaIOSTheme.secondary
        case .accent: return CinemaIOSTheme.primary.opacity(0.95)
        }
    }

    private var bg: Color {
        switch style {
        case .solid: return Color.white.opacity(0.09)
        case .outlined: return Color.clear
        case .accent: return Color.white.opacity(0.14)
        }
    }

    private var border: Color {
        switch style {
        case .solid: return Color.white.opacity(0.14)
        case .outlined: return Color.white.opacity(0.20)
        case .accent: return Color.white.opacity(0.24)
        }
    }
}

struct CinemaIOSProgressBar: View {
    let percent: Double
    var height: CGFloat = 3

    private var clamped: CGFloat {
        CGFloat(min(1, max(0, percent / 100.0)))
    }

    var body: some View {
        ZStack(alignment: .leading) {
            Capsule().fill(Color.white.opacity(0.26))
            Capsule()
                .fill(CinemaIOSTheme.amberGlow)
                .scaleEffect(x: clamped, y: 1, anchor: .leading)
        }
        .frame(height: height)
    }
}

struct CinemaIOSSkeletonGrid: View {
    var minWidth: CGFloat = 108
    var aspect: CGFloat = 2.0 / 3.0

    var body: some View {
        let cols = [GridItem(.adaptive(minimum: minWidth, maximum: minWidth * 1.55), spacing: 12)]
        LazyVGrid(columns: cols, spacing: 18) {
            ForEach(0..<9, id: \.self) { _ in
                VStack(alignment: .leading, spacing: 6) {
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(Color.white.opacity(0.06))
                        .aspectRatio(aspect, contentMode: .fit)
                    RoundedRectangle(cornerRadius: 4)
                        .fill(Color.white.opacity(0.06))
                        .frame(height: 12)
                    RoundedRectangle(cornerRadius: 4)
                        .fill(Color.white.opacity(0.04))
                        .frame(width: 58, height: 10)
                }
            }
        }
        .redacted(reason: .placeholder)
    }
}
