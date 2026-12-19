import SafariServices
import SwiftUI

/// 工坊交付完整验收抽屉：改前/改后实拍截图、改动文件、彩色 Diff、在线预览与三动作（采纳上线 / 打回重改 / 不要这份）。
struct WorkshopDetailSheet: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss
    let deliverableID: Int

    @State private var detail: DeliverableDetailResponse?
    @State private var loading = true
    @State private var errText: String?
    @State private var showDiff = true
    @State private var feedback = ""
    @State private var showingRevise = false
    @State private var confirmingMerge = false
    @State private var confirmingDiscard = false
    @State private var safariURL: URL?
    @State private var acting = false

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
                } else if let d = detail {
                    content(d)
                }
            }
            .background(palette.canvas.ignoresSafeArea())
            .navigationTitle("验收改动")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("关闭") { dismiss() }
                }
            }
            .sheet(isPresented: Binding(get: { safariURL != nil }, set: { if !$0 { safariURL = nil } })) {
                if let url = safariURL {
                    SafariPreviewView(url: url).ignoresSafeArea()
                }
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .tint(palette.accent)
        .task { await load() }
    }

    private func content(_ resp: DeliverableDetailResponse) -> some View {
        let item = resp.deliverable
        let title = (item.taskTitle?.isEmpty == false ? item.taskTitle : nil) ?? item.title
        return ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                VStack(alignment: .leading, spacing: 6) {
                    HStack(spacing: 8) {
                        if let proj = item.project, !proj.isEmpty {
                            Text(proj)
                                .hkFont(12, .semibold)
                                .foregroundStyle(palette.inkMuted)
                        }
                        if let st = item.stateShort, !st.isEmpty {
                            Text(st)
                                .hkFont(11.5, .semibold)
                                .foregroundStyle(palette.accentText)
                        }
                    }
                    Text(title)
                        .hkFont(20, .bold)
                        .kerning(-0.4)
                        .foregroundStyle(palette.inkPrimary)
                    if let summary = item.summary, !summary.isEmpty {
                        Text(summary)
                            .hkFont(14.5)
                            .lineSpacing(3)
                            .foregroundStyle(palette.inkSecondary)
                    }
                    let meta = [item.coderLabel, item.diffStat, item.reviewWords].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
                    if !meta.isEmpty {
                        Text(meta)
                            .hkFont(12.5, .regular, mono: true)
                            .foregroundStyle(palette.inkMuted)
                    }
                }

                if let preview = item.previewUrl, !preview.isEmpty, let url = resolvePreviewURL(preview) {
                    SpaceActionPill(label: "打开在线预览", style: .secondary) {
                        safariURL = url
                    }
                }

                // 实拍截图对比
                if !item.screenshots.isEmpty {
                    SpaceThinRule()
                    VStack(alignment: .leading, spacing: 10) {
                        SpaceSectionTitle(title: "实拍截图", count: item.screenshots.count)
                        ForEach(item.screenshots) { shot in
                            VStack(alignment: .leading, spacing: 6) {
                                if !shot.label.isEmpty {
                                    Text(shot.label)
                                        .hkFont(12.5, .medium)
                                        .foregroundStyle(palette.inkMuted)
                                }
                                AuthRemoteImage(path: shot.url)
                            }
                        }
                    }
                }

                // 改动文件列表
                if !item.filesChanged.isEmpty {
                    SpaceThinRule()
                    VStack(alignment: .leading, spacing: 8) {
                        SpaceSectionTitle(title: "改动文件", count: item.filesChanged.count)
                        ForEach(item.filesChanged, id: \.self) { file in
                            Text(file)
                                .font(.system(size: 12.5, design: .monospaced))
                                .foregroundStyle(palette.inkSecondary)
                                .lineLimit(1)
                                .truncationMode(.middle)
                        }
                    }
                }

                // Diff 折叠区
                if !resp.diff.isEmpty {
                    SpaceThinRule()
                    VStack(alignment: .leading, spacing: 8) {
                        Button {
                            withAnimation(HakoniwaTheme.snappy) { showDiff.toggle() }
                        } label: {
                            HStack {
                                SpaceSectionTitle(title: "改动详情 (Diff)")
                                Image(systemName: showDiff ? "chevron.up" : "chevron.down")
                                    .hkFont(11, .semibold)
                                    .foregroundStyle(palette.inkMuted)
                            }
                        }
                        .buttonStyle(.plain)

                        if showDiff {
                            ScrollView(.horizontal, showsIndicators: false) {
                                VStack(alignment: .leading, spacing: 1) {
                                    ForEach(Array(resp.diff.components(separatedBy: "\n").prefix(160).enumerated()), id: \.offset) { _, line in
                                        Text(line)
                                            .font(.system(size: 11.5, design: .monospaced))
                                            .foregroundStyle(diffColor(line))
                                    }
                                }
                                .padding(10)
                            }
                            .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                        }
                    }
                }

                // 底部完整三动作
                if life.owner {
                    SpaceThinRule()
                    if showingRevise {
                        VStack(alignment: .leading, spacing: 8) {
                            TextField("写清楚哪里要重改…", text: $feedback, axis: .vertical)
                                .hkFont(15)
                                .foregroundStyle(palette.inkPrimary)
                                .padding(12)
                                .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                            HStack(spacing: 10) {
                                SpaceActionPill(label: "提交重改", style: .recommended) {
                                    let fb = feedback.trimmingCharacters(in: .whitespacesAndNewlines)
                                    guard !fb.isEmpty else { return }
                                    acting = true
                                    Task {
                                        let ok = await life.reviseDeliverable(item.deliverableId, feedback: fb)
                                        acting = false
                                        if ok {
                                            dismiss()
                                        } else {
                                            errText = life.error ?? "打回重改失败，请稍后再试"
                                        }
                                    }
                                }
                                SpaceQuietButton(label: "取消") { showingRevise = false }
                            }
                        }
                    } else {
                        WrappingFlowRow(spacing: 10) {
                            if item.canMerge != false {
                                SpaceActionPill(label: "采纳上线", style: .primary) { confirmingMerge = true }
                            }
                            if item.canRevise != false {
                                SpaceActionPill(label: "打回重改", style: .secondary) { showingRevise = true }
                            }
                            if item.canDiscard != false {
                                SpaceQuietButton(label: "不要这份", tone: palette.coral) {
                                    confirmingDiscard = true
                                }
                            }
                        }
                    }
                }
            }
            .padding(18)
        }
        .scrollDismissesKeyboard(.interactively)
        .hkKeyboardDismissToolbar()
        .disabled(acting)
        .confirmationDialog("采纳「\(title)」并上线？", isPresented: $confirmingMerge, titleVisibility: .visible) {
            Button("确认上线") {
                acting = true
                Task {
                    let ok = await life.mergeDeliverable(item.deliverableId)
                    acting = false
                    if ok {
                        life.showNotice("已发起合并上线，稍后自动同步结果")
                        dismiss()
                    } else {
                        errText = life.error ?? "合并上线请求失败，请稍后再试"
                    }
                }
            }
            Button("取消", role: .cancel) {}
        }
        .confirmationDialog("丢弃「\(title)」并清理分支？", isPresented: $confirmingDiscard, titleVisibility: .visible) {
            Button("确认不要这份", role: .destructive) {
                guard !acting else { return }
                acting = true
                Task {
                    let ok = await life.discardDeliverable(item.deliverableId)
                    acting = false
                    if ok {
                        dismiss()
                    } else {
                        errText = life.error ?? "丢弃改动失败，请稍后再试"
                    }
                }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("会清理这份改动的分支，线上版本不受影响。")
        }
    }

    private func diffColor(_ line: String) -> Color {
        if line.hasPrefix("+") && !line.hasPrefix("+++") { return palette.mint }
        if line.hasPrefix("-") && !line.hasPrefix("---") { return palette.coral }
        if line.hasPrefix("@@") { return palette.accentText }
        return palette.inkSecondary
    }

    private func resolvePreviewURL(_ raw: String) -> URL? {
        if let u = URL(string: raw), u.scheme == "http" || u.scheme == "https" { return u }
        guard let origin = life.client?.origin else { return nil }
        return URL(string: origin + (raw.hasPrefix("/") ? raw : "/\(raw)"))
    }

    private func load() async {
        loading = true
        do {
            detail = try await life.fetchDeliverableDetail(id: deliverableID)
            errText = nil
        } catch {
            errText = error.localizedDescription
        }
        loading = false
    }
}

struct AuthRemoteImage: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    let path: String
    @State private var image: UIImage?
    @State private var failed = false
    @State private var retryTick = 0
    @State private var previewURL: URL?

    var body: some View {
        Group {
            if let image {
                Button {
                    if let data = image.jpegData(compressionQuality: 0.94) {
                        let url = FileManager.default.temporaryDirectory
                            .appendingPathComponent("工坊截图-\(abs(path.hashValue)).jpg")
                        try? data.write(to: url, options: .atomic)
                        previewURL = url
                    }
                } label: {
                    Image(uiImage: image)
                        .resizable()
                        .scaledToFit()
                        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .strokeBorder(palette.divider, lineWidth: 0.75)
                        )
                }
                .buttonStyle(.plain)
            } else if failed {
                Button {
                    HibiHaptics.light()
                    retryTick += 1
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: "arrow.clockwise")
                            .hkFont(12, .semibold)
                        Text("截图加载失败，点此重试")
                            .hkFont(12.5, .medium)
                    }
                    .foregroundStyle(palette.inkSecondary)
                    .frame(maxWidth: .infinity, minHeight: 44)
                    .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                }
                .buttonStyle(.plain)
            } else {
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(palette.surface)
                    .frame(height: 150)
                    .overlay(ProgressView().tint(palette.inkMuted))
            }
        }
        .quickLookPreview($previewURL)
        .task(id: "\(path)#\(retryTick)") {
            failed = false
            if let decoded = await life.loadAnyOwnImage(path) {
                image = decoded
            } else {
                failed = true
            }
        }
    }
}

struct SafariPreviewView: UIViewControllerRepresentable {
    let url: URL
    func makeUIViewController(context: Context) -> SFSafariViewController {
        SFSafariViewController(url: url)
    }
    func updateUIViewController(_ uiViewController: SFSafariViewController, context: Context) {}
}
