import SwiftUI
#if HIBI_UNIT_TESTS
@testable import Hibi
#endif

struct ShareSheetView: View {
    @ObservedObject var model: ShareSessionModel
    var onCancel: () -> Void
    var onComplete: () -> Void
    @FocusState private var noteFocused: Bool
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @ScaledMetric(relativeTo: .body) private var typeScale: CGFloat = 1

    private func sFont(_ size: CGFloat, weight: Font.Weight = .regular, maxScale: CGFloat = 1.75) -> Font {
        let clamped = min(max(typeScale, 0.88), maxScale)
        return .system(size: size * clamped, weight: weight)
    }

    private var isLight: Bool { colorScheme == .light }

    private var canvas: Color {
        isLight
            ? Color(red: 0xFA / 255.0, green: 0xF9 / 255.0, blue: 0xF7 / 255.0)
            : Color(red: 0x12 / 255.0, green: 0x11 / 255.0, blue: 0x10 / 255.0)
    }

    private var surface: Color {
        isLight
            ? Color(red: 0xF1 / 255.0, green: 0xEE / 255.0, blue: 0xE8 / 255.0)
            : Color(red: 0x1B / 255.0, green: 0x19 / 255.0, blue: 0x17 / 255.0)
    }

    private var divider: Color {
        isLight ? Color.black.opacity(0.08) : Color.white.opacity(0.09)
    }

    private var inkPrimary: Color {
        isLight
            ? Color(red: 0x1A / 255.0, green: 0x19 / 255.0, blue: 0x17 / 255.0)
            : Color(red: 1.0, green: 0.992, blue: 0.973)
    }

    private var inkSecondary: Color {
        isLight
            ? Color(red: 0x4E / 255.0, green: 0x49 / 255.0, blue: 0x42 / 255.0)
            : Color(red: 1.0, green: 0.980, blue: 0.945).opacity(0.82)
    }

    private var inkMuted: Color {
        isLight
            ? Color(red: 0x70 / 255.0, green: 0x6A / 255.0, blue: 0x62 / 255.0)
            : Color(red: 1.0, green: 0.972, blue: 0.922).opacity(0.56)
    }

    private var primaryButtonFill: Color {
        isLight
            ? Color(red: 0x1A / 255.0, green: 0x19 / 255.0, blue: 0x17 / 255.0)
            : Color(red: 0.93, green: 0.66, blue: 0.30)
    }

    private var primaryButtonInk: Color {
        isLight
            ? Color(red: 0xFA / 255.0, green: 0xF9 / 255.0, blue: 0xF7 / 255.0)
            : Color(red: 0x24 / 255.0, green: 0x16 / 255.0, blue: 0x08 / 255.0)
    }

    private var accentTint: Color {
        isLight
            ? Color(red: 0.72, green: 0.43, blue: 0.08)
            : Color(red: 0.93, green: 0.66, blue: 0.30)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            headerBar

            ScrollView(showsIndicators: false) {
                VStack(alignment: .leading, spacing: 16) {
                    if model.loadingItems {
                        HStack(spacing: 10) {
                            ProgressView().tint(accentTint)
                            Text("正在读取分享内容…")
                                .font(sFont(14))
                                .foregroundStyle(inkMuted)
                        }
                        .frame(maxWidth: .infinity, minHeight: 96, alignment: .center)
                    } else {
                        previewBlock
                        receiptBlock
                    }

                    if model.receiptDraft == nil && model.sharedBookFiles.isEmpty {
                        noteField
                    }

                    if let err = model.errorMessage {
                        Text(err)
                            .font(sFont(13))
                            .foregroundStyle(Color(red: 0.88, green: 0.30, blue: 0.26))
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.bottom, 8)
            }
            .scrollDismissesKeyboard(.interactively)
        }
        .padding(.horizontal, 20)
        .padding(.top, 18)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .safeAreaInset(edge: .bottom) {
            submitButton
                .padding(.horizontal, 20)
                .padding(.top, 8)
                .padding(.bottom, 20)
                .background(canvas)
        }
        .background(canvas.ignoresSafeArea())
        .animation(reduceMotion ? nil : .snappy(duration: 0.18, extraBounce: 0), value: model.loadingItems)
        .animation(reduceMotion ? nil : .snappy(duration: 0.18, extraBounce: 0), value: model.sending)
    }

    private var headerBar: some View {
        HStack(alignment: .center) {
            Button("取消", action: onCancel)
                .font(sFont(15, weight: .regular, maxScale: 1.45))
                .foregroundStyle(inkSecondary)
                .disabled(model.sending)

            Spacer()

            Text("箱庭")
                .font(sFont(16, weight: .semibold, maxScale: 1.45))
                .tracking(-0.3)
                .foregroundStyle(inkPrimary)

            Spacer()

            Text(model.modeHint)
                .font(sFont(12, weight: .medium, maxScale: 1.35))
                .lineLimit(1)
                .foregroundStyle(inkMuted)
        }
    }

    @ViewBuilder
    private var previewBlock: some View {
        VStack(alignment: .leading, spacing: 12) {
            if !model.sharedBookFiles.isEmpty {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(Array(model.sharedBookFiles.enumerated()), id: \.offset) { _, item in
                        HStack(spacing: 10) {
                            Image(systemName: "book.closed.fill")
                                .font(sFont(16, weight: .semibold))
                                .foregroundStyle(accentTint)
                            VStack(alignment: .leading, spacing: 2) {
                                Text(item.name)
                                    .font(sFont(14.5, weight: .semibold))
                                    .foregroundStyle(inkPrimary)
                                    .lineLimit(2)
                                Text("导入到箱庭书库，打开即永久离线可读")
                                    .font(sFont(12))
                                    .foregroundStyle(inkMuted)
                            }
                            Spacer(minLength: 0)
                        }
                        .padding(12)
                        .background(surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                    }
                }
            }

            if !model.thumbnails.isEmpty {
                HStack(spacing: 6) {
                    ForEach(Array(model.thumbnails.enumerated()), id: \.offset) { _, img in
                        Image(uiImage: img)
                            .resizable()
                            .scaledToFill()
                            .frame(width: 74, height: 74)
                            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                            .overlay(
                                RoundedRectangle(cornerRadius: 12, style: .continuous)
                                    .strokeBorder(divider, lineWidth: 0.75)
                            )
                    }
                }
            }

            if !model.pageTitle.isEmpty || !model.sharedText.isEmpty || !model.sharedURL.isEmpty {
                VStack(alignment: .leading, spacing: 5) {
                    if !model.pageTitle.isEmpty {
                        Text(model.pageTitle)
                            .font(sFont(15, weight: .semibold))
                            .foregroundStyle(inkPrimary)
                            .lineLimit(3)
                    }
                    if !model.sharedText.isEmpty {
                        Text(model.sharedText)
                            .font(sFont(14))
                            .foregroundStyle(inkSecondary)
                            .lineLimit(4)
                    }
                    if !model.sharedURL.isEmpty {
                        HStack(spacing: 5) {
                            Image(systemName: "link")
                                .font(sFont(11, weight: .medium, maxScale: 1.4))
                            Text(Self.cleanHostOrURL(model.sharedURL))
                                .font(sFont(12, weight: .regular))
                                .lineLimit(1)
                        }
                        .foregroundStyle(inkMuted)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.vertical, 4)
            }
        }
    }

    @ViewBuilder
    private var receiptBlock: some View {
        if let draft = model.receiptDraft {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("识图记账草稿")
                        .font(sFont(13, weight: .semibold))
                        .foregroundStyle(inkMuted)
                    Spacer()
                    Button("改为普通分享") {
                        model.receiptDraft = nil
                    }
                    .font(sFont(12, weight: .medium))
                    .foregroundStyle(accentTint)
                }

                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(["个人收支", "代购", "合伙卡牌", "自营生意"], id: \.self) { bk in
                            let selected = draft.book == bk
                            Button {
                                model.receiptDraft?.book = bk
                            } label: {
                                Text(bk)
                                    .font(sFont(12.5, weight: selected ? .semibold : .regular))
                                    .foregroundStyle(selected ? primaryButtonInk : inkPrimary)
                                    .padding(.horizontal, 11)
                                    .padding(.vertical, 6)
                                    .background(selected ? primaryButtonFill : surface, in: Capsule())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }

                TextField("商户名称", text: Binding(
                    get: { model.receiptDraft?.merchant ?? "" },
                    set: { model.receiptDraft?.merchant = $0 }
                ))
                .font(sFont(15, weight: .medium))
                .foregroundStyle(inkPrimary)
                .padding(11)
                .background(surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))

                HStack(spacing: 8) {
                    TextField("金额", text: $model.receiptAmountText)
                        .keyboardType(.decimalPad)
                        .font(sFont(18, weight: .bold))
                        .foregroundStyle(inkPrimary)
                        .padding(11)
                        .background(surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    Text("\(draft.currency) · \(draft.category)")
                        .font(sFont(13, weight: .medium))
                        .foregroundStyle(inkSecondary)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 12)
                        .background(surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                }
            }
        } else if model.parsingReceipt || model.canScanReceipt {
            Button {
                UIImpactFeedbackGenerator(style: .light).impactOccurred()
                Task { await model.scanAsReceipt() }
            } label: {
                HStack(spacing: 6) {
                    if model.parsingReceipt {
                        ProgressView().tint(accentTint).controlSize(.small)
                        Text("正在识别金额与归属账本…")
                    } else {
                        Image(systemName: "doc.text.viewfinder")
                            .font(sFont(13.5, weight: .semibold))
                        Text("识图记一笔账")
                    }
                }
                .font(sFont(13.5, weight: .semibold))
                .foregroundStyle(inkPrimary)
                .padding(.horizontal, 14)
                .padding(.vertical, 9)
                .background(surface, in: Capsule())
            }
            .buttonStyle(.plain)
            .disabled(model.parsingReceipt)
        }
    }

    private var noteField: some View {
        TextField("补充一句说明（可选）", text: $model.note, axis: .vertical)
            .focused($noteFocused)
            .lineLimit(1...4)
            .font(sFont(15))
            .foregroundStyle(inkPrimary)
            .padding(.horizontal, 14)
            .padding(.vertical, 12)
            .background(surface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    private var submitButton: some View {
        Button {
            UIImpactFeedbackGenerator(style: .light).impactOccurred()
            noteFocused = false
            Task { await model.submit(onComplete: onComplete) }
        } label: {
            HStack(spacing: 8) {
                if model.sending {
                    ProgressView()
                        .tint(primaryButtonInk)
                        .controlSize(.small)
                    Text("正在送进箱庭…")
                } else if model.sentDone {
                    Image(systemName: "checkmark")
                        .font(sFont(14, weight: .bold, maxScale: 1.5))
                    Text(!model.sharedBookFiles.isEmpty ? "已导入书库" : (model.receiptDraft != nil ? "已记入账本" : "已送达"))
                } else if !model.sharedBookFiles.isEmpty {
                    Text(model.sharedBookFiles.count == 1 ? "导入书库" : "导入 \(model.sharedBookFiles.count) 本书")
                } else if let draft = model.receiptDraft {
                    Text("确认记入「\(draft.book)」")
                } else {
                    Text("丢进箱庭")
                }
            }
            .font(sFont(16, weight: .semibold, maxScale: 1.5))
            .foregroundStyle(primaryButtonInk)
            .frame(maxWidth: .infinity)
            .padding(.vertical, 14)
            .background(
                primaryButtonFill.opacity(model.canSubmit || model.sending || model.sentDone ? 1.0 : 0.36),
                in: Capsule()
            )
        }
        .buttonStyle(.plain)
        .disabled(!model.canSubmit)
    }

    private static func cleanHostOrURL(_ raw: String) -> String {
        if let u = URL(string: raw), let host = u.host, !host.isEmpty {
            let path = u.path == "/" ? "" : u.path
            return host + path
        }
        return raw
    }
}
