import SwiftUI

/// 原件底册核对单抽屉（/api/cellar/sheet）：供经济分类/煤炉漏斗/项目下钻查看真实明细。
struct CellarDrilldownSheet: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss

    let kind: String
    let ident: String
    let fallbackTitle: String

    @State private var sheet: CellarSheetResponse?
    @State private var loading = true
    @State private var errText: String?

    var body: some View {
        NavigationStack {
            Group {
                if loading {
                    ProgressView().tint(palette.inkMuted).frame(maxWidth: .infinity, maxHeight: .infinity)
                } else if let errText {
                    VStack(spacing: 12) {
                        Text(errText).hkFont(14).foregroundStyle(palette.coral)
                        SpaceActionPill(label: "重试", style: .secondary) {
                            Task { await load() }
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else if let sheet {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 18) {
                            if !sheet.subtitle.isEmpty {
                                Text(sheet.subtitle)
                                    .hkFont(13.5)
                                    .foregroundStyle(palette.inkMuted)
                            }
                            if !sheet.summary.isEmpty {
                                Text(sheet.summary)
                                    .hkFont(15)
                                    .lineSpacing(3)
                                    .foregroundStyle(palette.inkPrimary)
                            }
                            if !sheet.fields.isEmpty {
                                VStack(alignment: .leading, spacing: 8) {
                                    ForEach(sheet.fields) { f in
                                        HStack {
                                            Text(f.label)
                                                .hkFont(13)
                                                .foregroundStyle(palette.inkMuted)
                                            Spacer()
                                            Text(f.value)
                                                .hkFont(13.5, .semibold, mono: true)
                                                .foregroundStyle(palette.inkPrimary)
                                        }
                                    }
                                }
                                .padding(14)
                                .background(palette.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                            }
                            if !sheet.bodyText.isEmpty {
                                Text(sheet.bodyText)
                                    .hkFont(14.5)
                                    .lineSpacing(4)
                                    .foregroundStyle(palette.inkSecondary)
                                    .textSelection(.enabled)
                            }
                            if !sheet.items.isEmpty {
                                SpaceThinRule()
                                VStack(alignment: .leading, spacing: 10) {
                                    SpaceSectionTitle(title: "原件明细", count: sheet.items.count)
                                    ForEach(Array(sheet.items.enumerated()), id: \.element.id) { idx, item in
                                        if idx > 0 { SpaceThinRule() }
                                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                                            VStack(alignment: .leading, spacing: 2) {
                                                Text(item.title)
                                                    .hkFont(14.5, .medium)
                                                    .foregroundStyle(palette.inkPrimary)
                                                let meta = [item.date, item.subtitle].filter { !$0.isEmpty }.joined(separator: " · ")
                                                if !meta.isEmpty {
                                                    Text(meta)
                                                        .hkFont(12.5)
                                                        .foregroundStyle(palette.inkMuted)
                                                }
                                            }
                                            Spacer()
                                            if !item.amountText.isEmpty {
                                                Text(item.amountText)
                                                    .hkFont(14, .semibold, mono: true)
                                                    .foregroundStyle(palette.inkPrimary)
                                            }
                                        }
                                    }
                                }
                            }
                        }
                        .padding(18)
                    }
                }
            }
            .background(palette.canvas.ignoresSafeArea())
            .navigationTitle(sheet?.title ?? fallbackTitle)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("关闭") { dismiss() }
                }
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .tint(palette.accent)
        .task { await load() }
    }

    private func load() async {
        loading = true
        do {
            sheet = try await life.fetchCellarSheet(kind: kind, id: ident)
            errText = nil
        } catch {
            errText = error.localizedDescription
        }
        loading = false
    }
}
