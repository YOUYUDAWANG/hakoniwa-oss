import SwiftUI

/// 原生分段胶囊选择器（取代网页风下划线页签，在 iOS 26/27 自动呈现原生液态玻璃滑动胶囊）。
struct SpaceSegmentedControl<Item: Identifiable & Hashable>: View {
    let items: [Item]
    @Binding var selection: Item
    let title: (Item) -> String

    var body: some View {
        Picker("", selection: $selection) {
            ForEach(items) { item in
                Text(title(item)).tag(item)
            }
        }
        .pickerStyle(.segmented)
        .labelsHidden()
        .onChange(of: selection) { _, _ in
            HibiHaptics.selection()
        }
    }
}

/// 内容层纯净浮纸容器（严禁叠厚玻璃或假边框，用清晰表面色与大圆角拉开主次）。
struct SpaceContentCard<Content: View>: View {
    @Environment(\.hkPalette) private var palette
    var padding: CGFloat = 16
    var cornerRadius: CGFloat = 20
    @ViewBuilder var content: () -> Content

    var body: some View {
        content()
            .padding(padding)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                palette.surface,
                in: RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
            )
    }
}

/// 重点大数字块（30pt+ 粗体等宽数字 + 上下小灰说明，无多余边框）。
struct SpaceMetricBlock: View {
    @Environment(\.hkPalette) private var palette
    var label: String
    var value: String
    var sub: String? = nil
    var tone: Color? = nil
    var hero: Bool = false

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label)
                .hkFont(12.5, .medium)
                .foregroundStyle(palette.inkMuted)
            Text(value)
                .hkFont(hero ? 32 : 28, .bold, mono: true)
                .kerning(-0.7)
                .foregroundStyle(tone ?? palette.inkPrimary)
                .lineLimit(1)
                .minimumScaleFactor(0.68)
            if let sub, !sub.isEmpty {
                Text(sub)
                    .hkFont(12)
                    .foregroundStyle(palette.inkMuted)
                    .lineLimit(1)
            }
        }
        .spaceTextHalo()
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// 空间内分组标题与细分隔线。
struct SpaceSectionTitle: View {
    @Environment(\.hkPalette) private var palette
    var title: String
    var count: Int? = nil
    var trailing: String? = nil

    var body: some View {
        HStack(spacing: 6) {
            Text(title)
                .hkFont(13, .semibold)
                .foregroundStyle(palette.inkMuted)
            if let count, count > 0 {
                Text("\(count)")
                    .hkFont(12, .semibold, mono: true)
                    .foregroundStyle(palette.inkSecondary)
            }
            Spacer()
            if let trailing, !trailing.isEmpty {
                Text(trailing)
                    .hkFont(12, .regular, mono: true)
                    .foregroundStyle(palette.inkMuted)
            }
        }
        .spaceTextHalo()
    }
}

struct SpaceThinRule: View {
    @Environment(\.hkPalette) private var palette
    var body: some View {
        Rectangle()
            .fill(palette.divider)
            .frame(height: 0.75)
    }
}

struct SpaceStatusBanner: View {
    @Environment(\.hkPalette) private var palette
    var message: String
    var onRetry: (() -> Void)? = nil

    var body: some View {
        HStack(spacing: 8) {
            Text(message)
                .hkFont(13.5, .medium)
                .foregroundStyle(palette.coral)
                .spaceTextHalo()
            Spacer(minLength: 4)
            if let onRetry {
                SpaceQuietButton(label: "重试", action: onRetry)
            }
        }
    }
}

/// 金额格式化（严格分币种，不乱换算）。
enum SpaceMoneyFormat {
    static func format(_ amount: Double, currency: String = "JPY") -> String {
        let code = currency.uppercased()
        let f = NumberFormatter()
        f.numberStyle = .decimal
        f.maximumFractionDigits = (code == "JPY" || code == "KRW") ? 0 : 2
        let num = f.string(from: NSNumber(value: amount)) ?? String(format: "%.0f", amount)
        switch code {
        case "JPY": return "¥\(num)"
        case "CNY", "RMB": return "CN¥\(num)"
        case "USD": return "$\(num)"
        case "EUR": return "€\(num)"
        default: return "\(num) \(code)"
        }
    }
}
