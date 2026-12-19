import AVFoundation
import MediaPlayer
import UIKit

/// 触屏播放器手势轴向状态机（纯数值逻辑，支持确定性单测；吸收 CupO-X iOS 边区保护与方向锁不变量）。
enum CinemaTouchAxis: Equatable {
    case none
    case undecided
    case ignored
    case brightness
    case volume
    case horizontal
    case longPressBoost
}

struct CinemaTouchGestureStateMachine {
    static let topSafeExclusion: CGFloat = 44
    static let bottomSafeExclusion: CGFloat = 36
    static let directionLockSlop: CGFloat = 8
    static let verticalDominanceRatio: CGFloat = 1.15
    static let fullRangeHeightFactor: CGFloat = 0.60

    private(set) var axis: CinemaTouchAxis = .none
    private var startPoint: CGPoint = .zero
    private var startBrightness: CGFloat = 0.5
    private var startVolume: CGFloat = 0.5
    private var startPosition: Double = 0
    private var totalDuration: Double = 0

    /// 长按 2.5× 快进与拖动互斥：仅在未进入亮度/音量/进度拖动时允许激活，激活后锁死所有拖动调节。
    mutating func beginLongPressBoost() -> Bool {
        guard axis == .none || axis == .undecided else { return false }
        axis = .longPressBoost
        return true
    }

    @discardableResult
    mutating func endLongPressBoost() -> Bool {
        guard axis == .longPressBoost else { return false }
        axis = .none
        return true
    }

    mutating func begin(
        at point: CGPoint,
        viewport: CGSize,
        brightness: CGFloat,
        volume: CGFloat,
        position: Double,
        duration: Double
    ) {
        // 长按加速态严格锁死，禁止拖动接管
        guard axis != .longPressBoost else { return }
        startPoint = point
        startBrightness = max(0, min(1, brightness))
        startVolume = max(0, min(1, volume))
        startPosition = max(0, position)
        totalDuration = max(0, duration)

        if point.y < Self.topSafeExclusion || point.y > viewport.height - Self.bottomSafeExclusion {
            axis = .ignored
        } else {
            axis = .undecided
        }
    }

    enum UpdateResult: Equatable {
        case none
        case brightness(CGFloat)
        case volume(CGFloat)
        case seek(targetSeconds: Double, deltaSeconds: Double)
    }

    mutating func update(to point: CGPoint, viewport: CGSize) -> UpdateResult {
        guard axis != .none, axis != .ignored, axis != .longPressBoost else { return .none }
        let dx = point.x - startPoint.x
        let dy = point.y - startPoint.y

        if axis == .undecided {
            let absX = abs(dx), absY = abs(dy)
            guard max(absX, absY) >= Self.directionLockSlop else { return .none }
            if absY >= absX * Self.verticalDominanceRatio {
                axis = startPoint.x < viewport.width * 0.5 ? .brightness : .volume
            } else {
                axis = .horizontal
            }
        }

        let spanH = max(120, viewport.height * Self.fullRangeHeightFactor)
        switch axis {
        case .brightness:
            let next = max(0, min(1, startBrightness + (-dy / spanH)))
            return .brightness(next)
        case .volume:
            let next = max(0, min(1, startVolume + (-dy / spanH)))
            return .volume(next)
        case .horizontal:
            guard totalDuration > 1 else { return .none }
            let spanW = max(160, viewport.width)
            // 横滑全屏宽约对应 90 秒（长片自动放大至最多 180 秒），既精准又顺手
            let rangeSec = min(180.0, max(45.0, totalDuration * 0.08))
            let delta = Double(dx / spanW) * rangeSec
            let target = max(0, min(totalDuration - 0.5, startPosition + delta))
            return .seek(targetSeconds: target, deltaSeconds: target - startPosition)
        case .none, .undecided, .ignored, .longPressBoost:
            return .none
        }
    }

    mutating func resetDrag() {
        if axis != .longPressBoost {
            axis = .none
        }
    }

    mutating func reset() {
        axis = .none
    }
}

/// iOS 系统亮度与硬件音量控制器：
/// - 切后台自动恢复进入播放器前的系统亮度，回前台重新采样控制中心亮度防“锁死亮度”；
/// - 通过离屏隐藏 `MPVolumeView` 驱动系统硬件音量，不弹系统遮挡方块。
@MainActor
final class CinemaIOSDeviceControls {
    private var hiddenVolumeView: MPVolumeView?
    private var savedSystemBrightness: CGFloat?
    private var customBrightness: CGFloat?
    private var suspendedForBackground = false
    private var active = false
    private var resignObserver: NSObjectProtocol?
    private var activeObserver: NSObjectProtocol?

    private func activeWindowScene() -> UIWindowScene? {
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        return scenes.first { $0.activationState == .foregroundActive } ?? scenes.first
    }

    private func activeScreen() -> UIScreen? {
        activeWindowScene()?.screen
    }

    private func activeWindow() -> UIWindow? {
        guard let scene = activeWindowScene() else { return nil }
        return scene.windows.first(where: \.isKeyWindow) ?? scene.windows.first
    }

    func beginSession() {
        guard !active else { return }
        active = true
        suspendedForBackground = false
        savedSystemBrightness = activeScreen()?.brightness
        customBrightness = nil
        installObservers()
        ensureHiddenVolumeView()
    }

    func endSession() {
        guard active else { return }
        active = false
        removeObservers()
        if customBrightness != nil, let baseline = savedSystemBrightness {
            activeScreen()?.brightness = baseline
        }
        customBrightness = nil
        savedSystemBrightness = nil
        suspendedForBackground = false
        hiddenVolumeView?.removeFromSuperview()
        hiddenVolumeView = nil
    }

    func currentBrightness() -> CGFloat {
        activeScreen()?.brightness ?? 0.5
    }

    func setBrightness(_ value: CGFloat) {
        let clamped = max(0, min(1, value))
        if savedSystemBrightness == nil {
            savedSystemBrightness = activeScreen()?.brightness
        }
        customBrightness = clamped
        activeScreen()?.brightness = clamped
    }

    func currentVolume() -> CGFloat {
        CGFloat(AVAudioSession.sharedInstance().outputVolume)
    }

    func setVolume(_ value: CGFloat) {
        let clamped = Float(max(0, min(1, value)))
        ensureHiddenVolumeView()
        if let slider = hiddenVolumeView?.subviews.compactMap({ $0 as? UISlider }).first {
            slider.setValue(clamped, animated: false)
            slider.sendActions(for: .touchUpInside)
        }
    }

    private func ensureHiddenVolumeView() {
        if let existing = hiddenVolumeView, existing.superview != nil { return }
        guard let win = activeWindow() else { return }
        let mv = hiddenVolumeView ?? MPVolumeView(frame: CGRect(x: -2000, y: -2000, width: 1, height: 1))
        mv.alpha = 0.01
        mv.isHidden = false
        mv.isUserInteractionEnabled = false
        mv.clipsToBounds = true
        win.addSubview(mv)
        hiddenVolumeView = mv
    }

    private func installObservers() {
        if resignObserver == nil {
            resignObserver = NotificationCenter.default.addObserver(
                forName: UIApplication.willResignActiveNotification,
                object: nil,
                queue: .main
            ) { [weak self] _ in
                Task { @MainActor [weak self] in
                    guard let self, self.active, self.customBrightness != nil, !self.suspendedForBackground else { return }
                    self.suspendedForBackground = true
                    if let baseline = self.savedSystemBrightness {
                        self.activeScreen()?.brightness = baseline
                    }
                }
            }
        }
        if activeObserver == nil {
            activeObserver = NotificationCenter.default.addObserver(
                forName: UIApplication.didBecomeActiveNotification,
                object: nil,
                queue: .main
            ) { [weak self] _ in
                Task { @MainActor [weak self] in
                    guard let self, self.active else { return }
                    if self.suspendedForBackground || self.customBrightness == nil {
                        if let fresh = self.activeScreen()?.brightness {
                            self.savedSystemBrightness = fresh
                        }
                        self.suspendedForBackground = false
                    }
                }
            }
        }
    }

    private func removeObservers() {
        if let o = resignObserver { NotificationCenter.default.removeObserver(o); resignObserver = nil }
        if let o = activeObserver { NotificationCenter.default.removeObserver(o); activeObserver = nil }
    }
}
