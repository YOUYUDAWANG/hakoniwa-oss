import AppKit
import SwiftUI

/// 原生 macOS 窗口后穿透毛玻璃（Apple HIG `.hudWindow`）
private struct HKHUDGlassBackdrop: NSViewRepresentable {
    func makeNSView(context: Context) -> NSVisualEffectView {
        let v = NSVisualEffectView()
        v.material = .hudWindow
        v.blendingMode = .behindWindow
        v.state = .active
        return v
    }

    func updateNSView(_ nsView: NSVisualEffectView, context: Context) {}
}

struct HKBottomIslandRootView: View {
    @ObservedObject var module: BottomIslandModule
    @ObservedObject var curtain: NotchCurtainClient
    @ObservedObject var call: VoiceCallEngine

    @FocusState private var inputFocused: Bool

    private let amber = Color(red: 0.94, green: 0.68, blue: 0.34)
    private let mint = Color(red: 0.20, green: 0.80, blue: 0.58)
    private let blue = Color(red: 0.38, green: 0.65, blue: 0.98)
    private let danger = Color(red: 0.92, green: 0.36, blue: 0.34)

    private var statusColor: Color {
        if call.phase.isActive { return amber }
        if curtain.attentionTaskCount > 0 { return amber }
        if !curtain.activeTasks.isEmpty { return blue }
        return mint
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if module.isPresented {
                commandCard
                    .transition(.opacity.combined(with: .scale(scale: 0.97, anchor: .top)))
            }
            Spacer(minLength: 0)
        }
        .animation(.easeOut(duration: 0.16), value: module.isPresented)
        .onChange(of: module.focusInputNonce) { _, _ in
            inputFocused = true
        }
    }

    private var commandCard: some View {
        VStack(alignment: .leading, spacing: 0) {
            // 第一行即 Spotlight 主输入行（零顶部杂烩按钮）
            HStack(spacing: 10) {
                Circle()
                    .fill(statusColor)
                    .frame(width: 8, height: 8)

                TextField("跟小夏说一句，或直接派发后台任务…", text: $curtain.inputText)
                    .textFieldStyle(.plain)
                    .font(.system(size: 15))
                    .foregroundStyle(.white.opacity(0.95))
                    .focused($inputFocused)
                    .onSubmit {
                        curtain.sendQuickMessage()
                    }

                Button {
                    if call.phase.isActive {
                        module.dismiss(restorePreviousApp: false)
                        NotchIslandModule.shared.toggleVoiceCallCurtain()
                    } else {
                        call.startCall()
                        module.dismiss(restorePreviousApp: false)
                    }
                } label: {
                    Image(systemName: call.phase.isActive ? "waveform" : "phone.fill")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(call.phase.isActive ? .black : .white.opacity(0.78))
                        .frame(width: 28, height: 28)
                        .background(Circle().fill(call.phase.isActive ? amber : Color.white.opacity(0.09)))
                }
                .buttonStyle(.plain)
                .help("给小夏打电话（通话波形自动停驻刘海耳翼）")

                if curtain.isSending {
                    Button {
                        curtain.stopActiveReply()
                    } label: {
                        Text(curtain.isStopping ? "停…" : "停止")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 5)
                            .background(Capsule().fill(danger))
                    }
                    .buttonStyle(.plain)
                    .disabled(curtain.isStopping)
                } else {
                    Button {
                        curtain.sendQuickMessage()
                    } label: {
                        Image(systemName: "arrow.up")
                            .font(.system(size: 11.5, weight: .bold))
                            .foregroundStyle(.black)
                            .frame(width: 28, height: 28)
                            .background(Circle().fill(amber))
                    }
                    .buttonStyle(.plain)
                    .disabled(curtain.inputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 13)

            // 仅当有流式回复或活跃任务时展开下方细行区
            if !curtain.replyText.isEmpty || !curtain.activeTasks.isEmpty {
                Divider().overlay(Color.white.opacity(0.08))

                VStack(alignment: .leading, spacing: 6) {
                    if !curtain.replyText.isEmpty {
                        Text(curtain.replyText)
                            .font(.system(size: 13))
                            .lineSpacing(3)
                            .foregroundStyle(.white.opacity(0.86))
                            .lineLimit(3)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.bottom, curtain.activeTasks.isEmpty ? 0 : 4)
                    }

                    ForEach(curtain.activeTasks.prefix(3)) { task in
                        HStack(spacing: 8) {
                            Button {
                                if let tid = task.threadID {
                                    module.dismiss(restorePreviousApp: false)
                                    module.onOpenTaskThread?(tid)
                                }
                            } label: {
                                HStack(spacing: 8) {
                                    Circle()
                                        .fill(task.needsAttention ? amber : blue)
                                        .frame(width: 6.5, height: 6.5)
                                    VStack(alignment: .leading, spacing: 1.5) {
                                        Text(task.title)
                                            .font(.system(size: 12.5, weight: .semibold))
                                            .foregroundStyle(.white.opacity(0.94))
                                            .lineLimit(1)
                                        let sub = [
                                            task.kindLabel,
                                            task.taskSource == "event" ? "自动预备" : "",
                                            task.planBadge,
                                            task.statusText,
                                        ].filter { !$0.isEmpty }.joined(separator: " · ")
                                        if !sub.isEmpty {
                                            Text(sub)
                                                .font(.system(size: 11.5))
                                                .foregroundStyle(.white.opacity(0.54))
                                                .lineLimit(1)
                                        }
                                    }
                                    Spacer(minLength: 4)
                                }
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)

                            if task.stoppable {
                                Button {
                                    curtain.stopBackgroundTask(task)
                                } label: {
                                    Text(task.stopping ? "停…" : "停止")
                                        .font(.system(size: 11, weight: .medium))
                                        .foregroundStyle(danger)
                                        .padding(.horizontal, 8)
                                        .padding(.vertical, 3.5)
                                        .background(Capsule().fill(danger.opacity(0.14)))
                                }
                                .buttonStyle(.plain)
                                .disabled(task.stopping)
                            }
                        }
                        .padding(.vertical, 3)
                    }
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 10)
            }

            Divider().overlay(Color.white.opacity(0.08))

            // 极轻 30pt 底部元数据行
            HStack(spacing: 12) {
                Button {
                    Task { await curtain.toggleEventTasksMode() }
                } label: {
                    HStack(spacing: 4.5) {
                        Circle()
                            .fill(curtain.eventTasksMode == "prepare" ? mint : (curtain.eventTasksMode == "observe" ? amber : Color.white.opacity(0.32)))
                            .frame(width: 5.5, height: 5.5)
                        Text(curtain.eventModeBusy ? "切换…" : curtain.eventModeShortLabel)
                            .font(.system(size: 11.5, weight: .medium))
                    }
                    .foregroundStyle(curtain.eventTasksMode == "prepare" ? mint : .white.opacity(0.62))
                }
                .buttonStyle(.plain)
                .disabled(curtain.eventModeBusy)

                Button {
                    module.dismiss(restorePreviousApp: false)
                    module.onOpenPosture?("review")
                } label: {
                    Text("复盘")
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(.white.opacity(0.66))
                }
                .buttonStyle(.plain)

                Button {
                    module.dismiss(restorePreviousApp: false)
                    module.onOpenPosture?("talk")
                } label: {
                    Text("打开主窗 ↗")
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(.white.opacity(0.66))
                }
                .buttonStyle(.plain)

                Spacer()

                Text("Esc 收起")
                    .font(.system(size: 11))
                    .foregroundStyle(.white.opacity(0.40))
            }
            .padding(.horizontal, 16)
            .frame(height: 32)
        }
        .background(
            ZStack {
                HKHUDGlassBackdrop()
                Color(red: 0.06, green: 0.055, blue: 0.05).opacity(0.56)
            }
            .clipShape(RoundedRectangle(cornerRadius: 20, style: .continuous))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .stroke(Color.white.opacity(0.13), lineWidth: 0.6)
        )
        .shadow(color: .black.opacity(0.42), radius: 28, x: 0, y: 12)
        .padding(.horizontal, 8)
        .padding(.top, 4)
    }
}
