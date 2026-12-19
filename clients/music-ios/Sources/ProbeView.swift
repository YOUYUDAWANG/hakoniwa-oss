#if DEBUG
import SwiftUI

struct ProbeView: View {
    let probe: PlaybackProbe
    @Environment(\.dismiss) private var dismiss

    private var results: [ProbeResult] { probe.summary?.results ?? probe.results }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Text("自动检查")
                    .font(.title2.weight(.semibold))
                    .tracking(-0.4)
                    .accessibilityAddTraits(.isHeader)
                Spacer()
                Button("完成") { dismiss() }
                    .frame(minHeight: 44)
            }

            HStack(spacing: 12) {
                if probe.isRunning { ProgressView().accessibilityHidden(true) }
                VStack(alignment: .leading, spacing: 4) {
                    Text(status).font(.subheadline.weight(.semibold)).monospacedDigit()
                    if let currentLabel = probe.currentLabel {
                        Text(currentLabel)
                            .font(.footnote)
                            .foregroundStyle(MusicPalette.secondary)
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: 0)
                if probe.isRunning {
                    Button("停止", action: probe.cancel).buttonStyle(.bordered)
                } else {
                    Button(results.isEmpty ? "开始" : "重新检查", action: probe.start).buttonStyle(.borderedProminent)
                        .tint(YinqiTheme.primaryButtonBg)
                        .foregroundStyle(YinqiTheme.primaryButtonFg)
                }
            }

            if probe.writeFailed {
                Text("报告写入失败").font(.footnote).foregroundStyle(MusicPalette.secondary)
            }
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    ForEach(results) { result in
                        resultRow(result)
                        Divider().overlay(YinqiTheme.hairline)
                    }
                }
            }
            .scrollBounceBehavior(.basedOnSize)
        }
        .padding(24)
        .frame(maxHeight: .infinity, alignment: .topLeading)
        .background(MusicPalette.background.ignoresSafeArea())
        .presentationDragIndicator(.visible)
    }

    private var status: String {
        if probe.isRunning { return "已检查 \(results.count) / \(ProbeSummary.expectedCount)" }
        if probe.summary?.state == .cancelled { return "已停止 · 检查 \(results.count) 首" }
        if probe.summary?.state == .libraryError { return "读取曲库失败" }
        if probe.summary == nil { return "等待检查" }
        let passed = results.filter(\.passed).count
        return "\(passed) / \(results.count) 项通过"
    }

    private func resultRow(_ result: ProbeResult) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: result.passed ? "checkmark.circle" : "exclamationmark.circle")
                .foregroundStyle(result.passed ? YinqiTheme.primary : MusicPalette.secondary)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 4) {
                Text(result.title ?? result.format.uppercased()).font(.subheadline.weight(.medium))
                Text([result.format.uppercased(), result.profile.rawValue, result.variant?.label]
                    .compactMap { $0 }.joined(separator: " · "))
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(MusicPalette.secondary)
                if !result.passed {
                    Text(result.issues.map(\.label).joined(separator: "、"))
                        .font(.caption)
                        .foregroundStyle(MusicPalette.secondary)
                } else if let duration = result.playerDuration {
                    Text("\(duration.formatted(.number.precision(.fractionLength(1)))) 秒")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(MusicPalette.secondary)
                }
                Text(result.seekMS.map { "跳转 \($0) 毫秒" } ?? "跳转 —")
                    .font(.caption.monospacedDigit())
                    .foregroundStyle(MusicPalette.secondary)
            }
            Spacer()
            Text(result.passed ? "通过" : "未通过")
                .font(.caption.weight(.medium))
                .foregroundStyle(MusicPalette.secondary)
        }
        .padding(.vertical, 10)
        .accessibilityElement(children: .combine)
    }
}
#endif
