import SwiftUI
import UIKit

/// 实验性外放双讲 AEC 真机自测页：把 6 项声学验收压缩成一次引导实测，页面退出自动停止并归还会话。
struct SpeakerDuplexAcousticTestView: View {
    @EnvironmentObject private var recorder: PhoneRecorder
    @Environment(\.hkPalette) private var palette
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.scenePhase) private var scenePhase
    @StateObject private var viewModel: SpeakerDuplexAcousticTestViewModel
    @State private var copiedFeedback = false

    @MainActor
    init(viewModel: SpeakerDuplexAcousticTestViewModel? = nil) {
        _viewModel = StateObject(wrappedValue: viewModel ?? SpeakerDuplexAcousticTestViewModel())
    }

    var body: some View {
        ScrollView(showsIndicators: false) {
            VStack(alignment: .leading, spacing: 20) {
                featureToggleSection
                SpaceThinRule()
                telemetrySection
                SpaceThinRule()
                actionsSection
                SpaceThinRule()
                checklistSection
            }
            .padding(.horizontal, 18)
            .padding(.top, 12)
            .padding(.bottom, 36)
        }
        .background(palette.canvas.ignoresSafeArea())
        .navigationTitle("外放双讲声学自测")
        .navigationBarTitleDisplayMode(.inline)
        .onAppear {
            viewModel.attachRecorderCoordinator(recorder)
            viewModel.refreshRoute()
        }
        .onChange(of: recorder.isRecording) { _, _ in
            viewModel.refreshRecorderStatus()
        }
        .onChange(of: scenePhase) { _, nextPhase in
            if nextPhase != .active {
                _ = viewModel.scheduleStopAndReleaseSession()
            }
        }
        .onDisappear {
            _ = viewModel.scheduleStopAndReleaseSession()
        }
    }

    // MARK: - 1. 实验开关

    private var featureToggleSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            Toggle(isOn: Binding(
                get: { viewModel.isFeatureEnabled },
                set: { next in
                    HibiHaptics.selection()
                    Task { await viewModel.setFeatureEnabled(next) }
                }
            )) {
                Text("开启外放双讲原型（默认关闭）")
                    .hkFont(15.5, .medium)
                    .foregroundStyle(palette.inkPrimary)
            }
            .tint(palette.accent)

            Text("仅用于本页声学验证，不影响日常按住说话与耳机听歌。")
                .hkFont(12.5)
                .foregroundStyle(palette.inkMuted)
        }
    }

    // MARK: - 2. 实时状态与麦克风能量

    private var telemetrySection: some View {
        VStack(alignment: .leading, spacing: 14) {
            SpaceSectionTitle(title: "实时声学遥测")

            statusRow(label: "音频路由", value: viewModel.routeDescription, tone: palette.inkPrimary)
            statusRow(label: "引擎状态", value: viewModel.engineStateLabel, tone: engineStateTone)
            statusRow(label: "随身录音", value: viewModel.recorderStatus.label, tone: recorderStatusTone)

            rmsMeterBlock

            HStack(alignment: .top, spacing: 12) {
                SpaceMetricBlock(
                    label: "插话打断",
                    value: "\(viewModel.bargeInCount) 次",
                    tone: viewModel.bargeInCount > 0 ? palette.mint : nil
                )
                SpaceMetricBlock(
                    label: "检测确认耗时",
                    value: viewModel.lastBargeInLatencyMs.map { "\($0) ms" } ?? (viewModel.bargeInCount > 0 ? "未测得" : "—"),
                    sub: "触发前连续 3 帧越过阈值"
                )
            }
        }
    }

    private func statusRow(label: String, value: String, tone: Color) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Text(label)
                .hkFont(13.5, .medium)
                .foregroundStyle(palette.inkMuted)
                .frame(width: 66, alignment: .leading)
            Text(value)
                .hkFont(14, .medium, mono: true)
                .foregroundStyle(tone)
                .frame(maxWidth: .infinity, alignment: .leading)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var rmsMeterBlock: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text("麦克风 RMS 能量")
                    .hkFont(13, .medium)
                    .foregroundStyle(palette.inkMuted)
                Spacer()
                Text(
                    String(
                        format: "实时 %.3f · 峰值 %.3f · 阈值 %.3f",
                        viewModel.currentRMS,
                        viewModel.peakRMS,
                        viewModel.bargeInRMSThreshold
                    )
                )
                .hkFont(12, .regular, mono: true)
                .foregroundStyle(palette.inkSecondary)
            }

            GeometryReader { geo in
                let width = max(geo.size.width, 1)
                let fillWidth = width * viewModel.normalizedRMSLevel
                let thresholdX = width * viewModel.normalizedThresholdPosition
                let isAboveThreshold = viewModel.currentRMS >= viewModel.bargeInRMSThreshold

                ZStack(alignment: .leading) {
                    Capsule()
                        .fill(palette.surfaceMuted)
                    Capsule()
                        .fill(isAboveThreshold ? palette.accent : palette.mint)
                        .frame(width: max(fillWidth, viewModel.currentRMS > 0 ? 4 : 0))
                        .animation(reduceMotion ? nil : .easeOut(duration: 0.08), value: viewModel.currentRMS)
                    Rectangle()
                        .fill(palette.inkPrimary.opacity(0.45))
                        .frame(width: 1.5, height: 14)
                        .offset(x: max(0, min(width - 1.5, thresholdX)))
                }
                .frame(height: 10)
                .frame(maxHeight: .infinity, alignment: .center)
            }
            .frame(height: 16)
        }
    }

    // MARK: - 3. 引导操作按钮

    private var actionsSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            if let error = viewModel.errorMessage, !error.isEmpty {
                Text(error)
                    .hkFont(13, .medium)
                    .foregroundStyle(palette.coral)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let notice = viewModel.statusNotice, !notice.isEmpty {
                Text(notice)
                    .hkFont(13, .medium)
                    .foregroundStyle(palette.accentText)
                    .fixedSize(horizontal: false, vertical: true)
            }

            Button {
                HibiHaptics.light()
                Task { await viewModel.startAndSpeakTestSentence() }
            } label: {
                Text("1. 播报 10 秒测试句（先静听 5 秒再开口打断）")
                    .hkFont(14.5, .semibold)
                    .foregroundStyle(palette.accentInk)
                    .multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.horizontal, 18)
                    .padding(.vertical, 12)
                    .frame(maxWidth: .infinity, minHeight: 46)
                    .background(palette.accent, in: Capsule())
            }
            .buttonStyle(HakoniwaPressStyle())
            .disabled(viewModel.isStarting)
            .opacity(viewModel.isFeatureEnabled && !viewModel.isStarting ? 1.0 : 0.55)

            Button {
                HibiHaptics.light()
                Task { await viewModel.stopAndReleaseSession() }
            } label: {
                Text("2. 停止并归还音频会话")
                    .hkFont(14.5, .medium)
                    .foregroundStyle(palette.inkPrimary)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 18)
                    .padding(.vertical, 11)
                    .frame(maxWidth: .infinity, minHeight: 44)
                    .background(palette.surfaceMuted, in: Capsule())
                    .overlay(Capsule().strokeBorder(palette.divider, lineWidth: 0.75))
            }
            .buttonStyle(HakoniwaPressStyle())
        }
    }

    // MARK: - 4. 六项真机验收清单与复制摘要

    private var checklistSection: some View {
        VStack(alignment: .leading, spacing: 12) {
            SpaceSectionTitle(
                title: "真机 6 项验收",
                trailing: "\(viewModel.passedCount)/\(SpeakerDuplexAcousticCheck.allCases.count)"
            )

            VStack(spacing: 0) {
                ForEach(Array(SpeakerDuplexAcousticCheck.allCases.enumerated()), id: \.element.id) { idx, item in
                    let isChecked = viewModel.checks[item] == true
                    Button {
                        HibiHaptics.selection()
                        viewModel.toggleCheck(item)
                    } label: {
                        HStack(alignment: .top, spacing: 12) {
                            Image(systemName: isChecked ? "checkmark.circle.fill" : "circle")
                                .font(.system(size: 18, weight: .medium))
                                .foregroundStyle(isChecked ? palette.mint : palette.inkMuted)
                                .padding(.top, 1)
                            VStack(alignment: .leading, spacing: 2) {
                                Text("\(item.index). \(item.title)")
                                    .hkFont(14.5, .medium)
                                    .foregroundStyle(palette.inkPrimary)
                                Text(item.detail)
                                    .hkFont(12.5)
                                    .foregroundStyle(palette.inkMuted)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                            Spacer(minLength: 4)
                        }
                        .padding(.vertical, 10)
                        .frame(minHeight: 44)
                        .multilineTextAlignment(.leading)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)

                    if idx < SpeakerDuplexAcousticCheck.allCases.count - 1 {
                        SpaceThinRule()
                    }
                }
            }

            HStack(spacing: 12) {
                SpaceActionPill(label: "复制验收摘要", style: .recommended) {
                    UIPasteboard.general.string = viewModel.buildAcceptanceSummary()
                    HibiHaptics.success()
                    copiedFeedback = true
                    Task { @MainActor in
                        try? await Task.sleep(for: .seconds(2))
                        copiedFeedback = false
                    }
                }
                if copiedFeedback {
                    Text("已复制，直接发回即可")
                        .hkFont(13, .medium)
                        .foregroundStyle(palette.mint)
                }
            }
            .padding(.top, 4)
        }
    }

    // MARK: - 状态色映射

    private var engineStateTone: Color {
        switch viewModel.engineState {
        case .idle: palette.inkSecondary
        case .listening: palette.mint
        case .speaking: palette.accentText
        case .interrupted, .yieldedToHeadphones: palette.accentText
        case .failed: palette.coral
        }
    }

    private var recorderStatusTone: Color {
        switch viewModel.recorderStatus {
        case .inactive: palette.inkMuted
        case .recording, .resumedAfterDuplex: palette.mint
        case .pausedForDuplex: palette.accentText
        }
    }
}
