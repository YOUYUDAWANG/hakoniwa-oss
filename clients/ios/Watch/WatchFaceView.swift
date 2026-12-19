import SwiftUI
import WatchKit

struct WatchFaceTimelineSchedule: TimelineSchedule {
    let everySecond: Bool

    func entries(from startDate: Date, mode: TimelineScheduleMode) -> AnyIterator<Date> {
        if everySecond && mode != .lowFrequency {
            var iter = PeriodicTimelineSchedule(from: startDate, by: 1.0).entries(from: startDate, mode: mode).makeIterator()
            return AnyIterator { iter.next() }
        }
        var iter = EveryMinuteTimelineSchedule().entries(from: startDate, mode: mode).makeIterator()
        return AnyIterator { iter.next() }
    }
}

/// 第 1 页：共享手势、前台状态和表盘信息。
struct WatchCompanionFaceView: View {
    @ObservedObject var rec: WatchRecorder
    @ObservedObject private var talk: WatchRaiseToSpeakEngine
    @ObservedObject private var sensors = WatchSensorHub.shared
    var onOpenControlPage: (WatchFaceContextCard.Destination) -> Void
    @AppStorage(WatchFaceStyle.storageKey) private var faceStyleRaw: String = WatchFaceStyle.modular.rawValue
    @Environment(\.isLuminanceReduced) private var isLuminanceReduced
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.scenePhase) private var scenePhase
    /// 长按时悬日正朝哪头走（true 充满、false 放空）；没在按是 nil
    @State private var holdTarget: Bool?
    @State private var holdCommitted = false

    init(rec: WatchRecorder, onOpenControlPage: @escaping (WatchFaceContextCard.Destination) -> Void) {
        self.rec = rec
        self._talk = ObservedObject(wrappedValue: rec.raiseToSpeak)
        self.onOpenControlPage = onOpenControlPage
    }

    private var activeStyle: WatchFaceStyle {
        #if DEBUG
        if let forced = WatchDesignShot.faceStyle { return forced }
        #endif
        return WatchFaceStyle(rawValue: faceStyleRaw) ?? .modular
    }

    /// 长按这么久才开或关：够长，袖口蹭到、手掌压到不会误触
    private static let holdSeconds = 1.2

    var body: some View {
        TimelineView(WatchFaceTimelineSchedule(everySecond: !isLuminanceReduced && scenePhase == .active)) { context in
            let state = faceState(at: context.date)
            ZStack {
                WatchFacePalette.pureBlack

                faceBody(for: state)
                    .animation(reduceMotion || isLuminanceReduced ? nil : .easeOut(duration: 0.16),
                               value: state.contextCard?.destination)
                    .accessibilityElement(children: .contain)
                    .accessibilityLabel(state.accessibilityTime)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .contentShape(Rectangle())
            // 正在收音时（无论抬腕还是手动触发），轻点表盘一下立即取消
            .onTapGesture {
                if case .capturing = talk.phase {
                    talk.cancelCapture()
                }
            }
            .onTapGesture(count: 2) {
                guard rec.isRecording else { return }
                rec.addBookmark(playHaptic: true)
            }
            // 长按表盘开或关。按住时悬日慢慢充满（或放空），到头震一下才算数；中途松手什么都不发生。
            .onLongPressGesture(minimumDuration: Self.holdSeconds, maximumDistance: 24) {
                holdCommitted = true
                toggleRunning()
            } onPressingChanged: { isPressing in
                if isPressing {
                    holdCommitted = false
                    withAnimation(reduceMotion ? nil : .linear(duration: Self.holdSeconds)) { holdTarget = !rec.isRecording }
                } else if !holdCommitted {
                    withAnimation(reduceMotion ? nil : .easeOut(duration: 0.16)) { holdTarget = nil }
                }
            }
            .onChange(of: rec.isRecording) { _, running in
                holdTarget = nil
                talk.setScreenActive(!isLuminanceReduced && scenePhase == .active, recordingActive: running)
            }
            .onChange(of: isLuminanceReduced) { _, dimmed in
                talk.setScreenActive(!dimmed && scenePhase == .active, recordingActive: rec.isRecording)
            }
            .onChange(of: scenePhase) { _, phase in
                talk.setScreenActive(!isLuminanceReduced && phase == .active, recordingActive: rec.isRecording)
            }
            .accessibilityAction(named: rec.isRecording ? "停下" : "开始") {
                toggleRunning()
            }
        }
        .ignoresSafeArea(.all)
        .onAppear {
            WKInterfaceDevice.current().isBatteryMonitoringEnabled = true
            rec.evaluateBatteryGuard()
            talk.setScreenActive(!isLuminanceReduced && scenePhase == .active, recordingActive: rec.isRecording)
        }
    }

    private func toggleRunning() {
        if rec.isRecording {
            WKInterfaceDevice.current().play(.stop)
            rec.stop()
        } else {
            WKInterfaceDevice.current().play(.start)
            Task {
                await rec.start()
                // 没开成（比如麦克风被占）：悬日退回空心，原因写在第 2 页
                if !rec.isRecording {
                    withAnimation(reduceMotion ? nil : .easeOut(duration: 0.16)) { holdTarget = nil }
                }
            }
        }
    }

    @ViewBuilder
    private func faceBody(for state: WatchFaceState) -> some View {
        let tapContext: () -> Void = {
            if case .capturing = talk.phase {
                talk.cancelCapture()
            } else {
                WKInterfaceDevice.current().play(.click)
                onOpenControlPage(state.contextCard?.destination ?? .talk)
            }
        }
        activeStyle.face(state, tap: tapContext)
    }

    private func faceState(at date: Date) -> WatchFaceState {
        var now = date
        var battery = currentBatteryPercent()
        #if DEBUG
        now = WatchDesignShot.date(date)
        battery = WatchDesignShot.battery ?? battery
        #endif
        let freshWeather = (rec.weather?.isFresh == true) ? rec.weather : nil
        let schedule = rec.schedule?.line(at: now) ?? (rec.previousSchedule == nil ? nil : "日程待刷新")
        var contextCard = WatchFaceContextResolver.resolve(
            now: now,
            focus: rec.activeFocus,
            topDecision: rec.topDecision,
            schedule: schedule,
            rainHint: freshWeather?.rainHint,
            latestReply: rec.lastReplyReceivedAt == nil ? nil : rec.herLatestReply,
            replyAt: rec.lastReplyReceivedAt, appointment: rec.schedule?.appointment(at: now), dimmed: isLuminanceReduced
        )
        let status: String?
        switch talk.phase {
        case .capturing: status = "正在听"
        case .armed: status = "可以开口了"
        case .sending: status = rec.lastQuickNoteStatus ?? "正在发送"
        case .idle: status = nil
        }
        if let status {
            contextCard = .init(leading: nil, title: status, subtitle: nil, progress: nil,
                                accent: .amber, isFocus: false, destination: .talk)
        } else if let mark = rec.recent.first, mark.kind == .bookmark,
                  (0..<8).contains(now.timeIntervalSince(mark.date)), !isLuminanceReduced {
            contextCard = .init(leading: "已标记", title: mark.date.formatted(date: .omitted, time: .standard),
                                subtitle: nil, progress: nil, accent: .amber, isFocus: false, destination: .recent)
        }
        return WatchFaceState(
            now: now,
            isRecording: rec.isRecording,
            flagged: rec.currentFlagged,
            needsAttention: rec.needsAttention,
            dimmed: isLuminanceReduced,
            schedule: isLuminanceReduced ? nil : schedule,
            battery: battery,
            sunFill: (holdTarget ?? rec.isRecording) ? 1 : 0,
            listeningPulse: talk.isCapturing,
            weather: freshWeather,
            heartRate: sensors.snapshot.heartRate,
            stepsToday: sensors.snapshot.stepsToday,
            contextCard: contextCard
        )
    }

    private func currentBatteryPercent() -> Int? {
        let raw = WKInterfaceDevice.current().batteryLevel
        guard raw >= 0 else { return nil }
        return min(100, max(0, Int((raw * 100).rounded())))
    }
}
