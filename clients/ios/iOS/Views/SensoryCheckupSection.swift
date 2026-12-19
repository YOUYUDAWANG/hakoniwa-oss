import SwiftUI
import UIKit

/// 设置页里的「今日采集」和「数据来源」两段（极简非 Form 原生风，适配浅暖纸白 / 暖黑 / 壁纸）。
struct SensoryCheckupSection: View {
    @EnvironmentObject var model: AppModel
    @EnvironmentObject var recorder: PhoneRecorder
    @EnvironmentObject var watch: WatchReceiver
    @Environment(\.hkPalette) private var palette
    @State private var recordError: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 24) {
            todaySection
            SpaceThinRule()
            sourcesSection
        }
        .task {
            await model.refreshSensoryQueues()
            await model.refreshVoiceStatus()
        }
    }

    // MARK: - 今日采集

    private var todaySection: some View {
        let ov = model.todayVoiceOverview
        let pending = model.pendingVAD + model.segmentsPendingUpload + watch.watchPendingTransfers
        return VStack(alignment: .leading, spacing: 14) {
            SpaceSectionTitle(title: "今日采集")

            HStack(alignment: .top, spacing: 12) {
                SpaceMetricBlock(label: "今天录下", value: "\(ov.totalSegments)")
                SpaceMetricBlock(label: "已存网盘", value: "\(ov.archivedToDrive)")
                SpaceMetricBlock(
                    label: "还没传完",
                    value: "\(pending)",
                    tone: pending > 0 ? palette.accentText : nil
                )
            }
            .accessibilityElement(children: .combine)

            watchRow

            if ov.gdriveWritable == false {
                Text("谷歌网盘暂时写不进去，录音先存在服务器上，不会丢。在电脑上的箱庭设置里重连一次网盘就好。")
                    .hkFont(13)
                    .foregroundStyle(palette.accentText)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let recordError {
                Text(recordError).hkFont(13).foregroundStyle(palette.coral)
            }
            if let err = model.lastError {
                Text(err).hkFont(13).foregroundStyle(palette.coral)
            }

            HStack {
                Text(model.lastSync.map { "上次同步 \(SensoryEvaluator.shortTime($0))" } ?? "还没同步过")
                    .hkFont(13, mono: true)
                    .foregroundStyle(palette.inkMuted)
                Spacer()
                if model.busy {
                    ProgressView().controlSize(.small)
                } else {
                    SpaceActionPill(label: "现在同步", style: .secondary) {
                        Task { await model.process(forceSensors: true) }
                    }
                }
            }
        }
    }

    private var watchRow: some View {
        controlRow(
            symbol: "applewatch",
            title: "手表",
            detail: watchStatusDetail,
            timerSince: watch.watchRecording ? watch.watchSince : nil
        ) {
            if watch.watchRecording {
                SpaceActionPill(label: "标记此刻", style: .secondary) {
                    watch.flagCurrentWatchSegment()
                }
            }
            SpaceActionPill(label: watch.watchRecording ? "停下" : "开始", style: watch.watchRecording ? .recommended : .secondary) {
                watch.setWatchRecording(!watch.watchRecording)
            }
        }
    }

    private var watchStatusDetail: String {
        if watch.watchRecording { return "在运行" }
        return watch.paired ? "没在运行" : "还没配对手表"
    }

    private var phoneRow: some View {
        let audio = SensoryEvaluator.audioSummary(
            model: model,
            phoneRecording: recorder.isRecording,
            watchRecording: false
        )
        return controlRow(
            symbol: "iphone",
            title: "手机",
            detail: audio.micGranted ? (recorder.isRecording ? "在运行" : "没在运行") : audio.detail,
            timerSince: recorder.isRecording ? recorder.since : nil
        ) {
            if !audio.micGranted {
                SpaceActionPill(label: audio.micDenied ? "去设置" : "允许", style: .secondary) {
                    performAction(audio.micDenied ? .openSettings : .microphone)
                }
            } else {
                if recorder.isRecording {
                    SpaceActionPill(label: recorder.currentFlagged ? "已标记" : "标记此刻", style: .secondary) {
                        recorder.flag()
                    }
                }
                SpaceActionPill(label: recorder.isRecording ? "停下" : "开始", style: recorder.isRecording ? .recommended : .secondary) {
                    Task {
                        if recorder.isRecording {
                            recorder.stop()
                        } else {
                            do {
                                try await recorder.start()
                                recordError = nil
                            } catch {
                                recordError = error.localizedDescription
                            }
                        }
                    }
                }
            }
        }
    }

    private func controlRow<Actions: View>(
        symbol: String,
        title: String,
        detail: String,
        timerSince: Date?,
        @ViewBuilder actions: () -> Actions
    ) -> some View {
        HStack(spacing: 12) {
            Image(systemName: symbol)
                .hkFont(16, .medium)
                .foregroundStyle(timerSince != nil ? palette.accent : palette.inkSecondary)
                .frame(width: 24)
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .hkFont(15.5, .medium)
                    .foregroundStyle(palette.inkPrimary)
                HStack(spacing: 6) {
                    Text(detail)
                    if let timerSince {
                        Text(timerSince, style: .timer)
                            .monospacedDigit()
                    }
                }
                .hkFont(13)
                .foregroundStyle(palette.inkMuted)
                .lineLimit(1)
            }
            Spacer(minLength: 8)
            actions()
        }
        .padding(.vertical, 2)
    }

    // MARK: - 数据来源

    private var sourcesSection: some View {
        VStack(alignment: .leading, spacing: 12) {
            SpaceSectionTitle(title: "数据来源")
            ForEach(SensoryEvaluator.evaluateRows(model: model)) { row in
                sensoryRow(row)
            }
        }
    }

    private func sensoryRow(_ item: SensoryRowStatus) -> some View {
        HStack(spacing: 12) {
            Image(systemName: item.symbol)
                .hkFont(15.5, .medium)
                .foregroundStyle(palette.inkSecondary)
                .frame(width: 24)
            VStack(alignment: .leading, spacing: 2) {
                Text(item.title)
                    .hkFont(15.5, .medium)
                    .foregroundStyle(palette.inkPrimary)
                Text(item.detail)
                    .hkFont(13, mono: true)
                    .foregroundStyle(item.lamp == .amber ? palette.accentText : palette.inkMuted)
                    .lineLimit(2)
            }
            Spacer(minLength: 8)
            if let actionTitle = item.actionTitle, let kind = item.actionKind {
                SpaceActionPill(label: actionTitle, style: .secondary) {
                    performAction(kind)
                }
            } else if item.lamp == .green {
                Image(systemName: "checkmark")
                    .hkFont(13, .semibold)
                    .foregroundStyle(palette.mint)
                    .accessibilityLabel("正常")
            }
        }
        .padding(.vertical, 2)
        .accessibilityElement(children: .combine)
    }

    private func performAction(_ kind: SensoryActionKind) {
        switch kind {
        case .health:
            Task { await model.authorizeHealth() }
        case .location:
            model.authorizeLocation()
        case .photos:
            Task { await model.authorizePhotos() }
        case .calendar:
            Task { await model.authorizeCalendarAndReminders() }
        case .microphone:
            Task { await model.authorizeMicrophone() }
        case .openSettings:
            if let url = URL(string: UIApplication.openSettingsURLString) {
                UIApplication.shared.open(url)
            }
        }
    }
}
