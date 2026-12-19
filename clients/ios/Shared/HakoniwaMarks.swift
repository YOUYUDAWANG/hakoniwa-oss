import SwiftUI

/// 箱庭四角微星几何符号（表盘重点暗记与隐蔽小组件共用）。
struct HakoniwaFourPointStar: Shape {
    func path(in rect: CGRect) -> Path {
        let cx = rect.midX
        let cy = rect.midY
        let rx = rect.width * 0.5
        let ry = rect.height * 0.5
        let ix = rx * 0.28
        let iy = ry * 0.28
        var p = Path()
        p.move(to: CGPoint(x: cx, y: cy - ry))
        p.addLine(to: CGPoint(x: cx + ix, y: cy - iy))
        p.addLine(to: CGPoint(x: cx + rx, y: cy))
        p.addLine(to: CGPoint(x: cx + ix, y: cy + iy))
        p.addLine(to: CGPoint(x: cx, y: cy + ry))
        p.addLine(to: CGPoint(x: cx - ix, y: cy + iy))
        p.addLine(to: CGPoint(x: cx - rx, y: cy))
        p.addLine(to: CGPoint(x: cx - ix, y: cy - iy))
        p.closeSubpath()
        return p
    }
}

/// 箱庭图标里的庭石：平底、圆肩、拱顶。
struct HakoniwaStone: Shape {
    func path(in r: CGRect) -> Path {
        let w = r.width
        let h = r.height
        let c = min(w, h) * 0.24
        var p = Path()
        p.move(to: CGPoint(x: r.minX + c, y: r.maxY))
        p.addLine(to: CGPoint(x: r.maxX - c, y: r.maxY))
        p.addQuadCurve(to: CGPoint(x: r.maxX, y: r.maxY - c), control: CGPoint(x: r.maxX, y: r.maxY))
        p.addCurve(
            to: CGPoint(x: r.midX, y: r.minY),
            control1: CGPoint(x: r.maxX, y: r.minY + h * 0.36),
            control2: CGPoint(x: r.midX + w * 0.31, y: r.minY)
        )
        p.addCurve(
            to: CGPoint(x: r.minX, y: r.maxY - c),
            control1: CGPoint(x: r.midX - w * 0.31, y: r.minY),
            control2: CGPoint(x: r.minX, y: r.minY + h * 0.36)
        )
        p.addQuadCurve(to: CGPoint(x: r.minX + c, y: r.maxY), control: CGPoint(x: r.minX, y: r.maxY))
        p.closeSubpath()
        return p
    }
}

/// 箱庭「禅石与悬日」极简矢量徽标（呼应 2026-11-19 ref 图标方案）。
struct HakoniwaMark: View {
    var size: CGFloat = 28
    var accent: Color = Color(red: 0.93, green: 0.66, blue: 0.30)

    var body: some View {
        ZStack {
            RoundedRectangle(cornerRadius: size * 0.28, style: .continuous)
                .fill(Color(red: 0x15 / 255.0, green: 0x14 / 255.0, blue: 0x13 / 255.0))
            Circle()
                .fill(accent)
                .frame(width: size * 0.28, height: size * 0.28)
                .offset(x: size * 0.14, y: -size * 0.18)
            HakoniwaStone()
                .fill(Color(red: 0.97, green: 0.95, blue: 0.91).opacity(0.9))
                .frame(width: size * 0.54, height: size * 0.40)
                .offset(x: -size * 0.06, y: size * 0.14)
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}
