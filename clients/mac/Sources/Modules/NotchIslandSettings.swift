import AppKit
import SwiftUI

enum HKNotchTriggerMode: String, CaseIterable {
    case hover = "hover"
    case clickOnly = "click"
}

enum HKNotchAnimStyle: String, CaseIterable {
    case snappy = "snappy"
    case silky = "silky"
    case gentle = "gentle"

    var openSpring: Animation {
        switch self {
        case .snappy: return .spring(response: 0.24, dampingFraction: 0.88, blendDuration: 0.04)
        case .silky:  return .spring(response: 0.34, dampingFraction: 0.78, blendDuration: 0.08)
        case .gentle: return .spring(response: 0.44, dampingFraction: 0.80, blendDuration: 0.10)
        }
    }

    var closeSpring: Animation {
        switch self {
        case .snappy: return .spring(response: 0.19, dampingFraction: 0.96, blendDuration: 0.03)
        case .silky:  return .spring(response: 0.24, dampingFraction: 0.94, blendDuration: 0.05)
        case .gentle: return .spring(response: 0.30, dampingFraction: 0.92, blendDuration: 0.06)
        }
    }

    var earSpring: Animation {
        switch self {
        case .snappy: return .spring(response: 0.22, dampingFraction: 0.88)
        case .silky:  return .spring(response: 0.32, dampingFraction: 0.82)
        case .gentle: return .spring(response: 0.40, dampingFraction: 0.84)
        }
    }
}

enum HKNotchSizePreset: String, CaseIterable {
    case compact = "compact"
    case standard = "standard"
    case spacious = "spacious"

    var expandedSize: CGSize {
        switch self {
        case .compact:  return CGSize(width: 528, height: 224)
        case .standard: return CGSize(width: 576, height: 244)
        case .spacious: return CGSize(width: 620, height: 264)
        }
    }
}

enum HKNotchScreenMode: String, CaseIterable {
    case builtInNotch = "builtin"
    case followMouse = "mouse"
}

enum HKNotchDefaultTab: String, CaseIterable {
    case smart = "smart"
    case xiaoxia = "xiaoxia"
    case focus = "focus"
    case burn = "burn"
    case shelf = "shelf"
    case music = "music"
}

/// 灵动岛 / 刘海幕布持久化设置（单一真源：UserDefaults + 实时双向同步给箱庭「设置 → 灵动岛」）
final class HKNotchPreferences: ObservableObject {
    static let shared = HKNotchPreferences()
    static let allTabKeys = ["xiaoxia", "focus", "burn", "shelf", "music"]

    private let d = UserDefaults.standard
    private let prefix = "hk.notch.pref."

    @Published var triggerMode: HKNotchTriggerMode { didSet { save("triggerMode", triggerMode.rawValue) } }
    @Published var hoverDelaySec: Double { didSet { save("hoverDelaySec", hoverDelaySec) } }
    @Published var gestureEnabled: Bool { didSet { save("gestureEnabled", gestureEnabled) } }
    @Published var hapticEnabled: Bool { didSet { save("hapticEnabled", hapticEnabled) } }
    @Published var animStyle: HKNotchAnimStyle { didSet { save("animStyle", animStyle.rawValue) } }
    @Published var sizePreset: HKNotchSizePreset { didSet { save("sizePreset", sizePreset.rawValue) } }
    @Published var albumGlow: Bool { didSet { save("albumGlow", albumGlow) } }
    @Published var screenMode: HKNotchScreenMode { didSet { save("screenMode", screenMode.rawValue) } }
    @Published var hideInFullscreenApps: Bool { didSet { save("hideInFullscreenApps", hideInFullscreenApps) } }
    @Published var earMusic: Bool { didSet { save("earMusic", earMusic) } }
    @Published var earFocus: Bool { didSet { save("earFocus", earFocus) } }
    @Published var earBurn: Bool { didSet { save("earBurn", earBurn) } }
    @Published var autoOpenShelfOnDrag: Bool { didSet { save("autoOpenShelfOnDrag", autoOpenShelfOnDrag) } }
    @Published var defaultTab: HKNotchDefaultTab { didSet { save("defaultTab", defaultTab.rawValue) } }
    @Published var enabledTabs: [String] { didSet { save("enabledTabs", enabledTabs) } }

    var onChange: (() -> Void)?

    private init() {
        let ud = UserDefaults.standard
        let p = "hk.notch.pref."
        triggerMode = HKNotchTriggerMode(rawValue: ud.string(forKey: p + "triggerMode") ?? "") ?? .hover
        hoverDelaySec = ud.object(forKey: p + "hoverDelaySec") != nil ? ud.double(forKey: p + "hoverDelaySec") : 0.20
        gestureEnabled = ud.object(forKey: p + "gestureEnabled") != nil ? ud.bool(forKey: p + "gestureEnabled") : true
        hapticEnabled = ud.object(forKey: p + "hapticEnabled") != nil ? ud.bool(forKey: p + "hapticEnabled") : true
        animStyle = HKNotchAnimStyle(rawValue: ud.string(forKey: p + "animStyle") ?? "") ?? .silky
        sizePreset = HKNotchSizePreset(rawValue: ud.string(forKey: p + "sizePreset") ?? "") ?? .standard
        albumGlow = ud.object(forKey: p + "albumGlow") != nil ? ud.bool(forKey: p + "albumGlow") : true
        screenMode = HKNotchScreenMode(rawValue: ud.string(forKey: p + "screenMode") ?? "") ?? .builtInNotch
        hideInFullscreenApps = ud.object(forKey: p + "hideInFullscreenApps") != nil ? ud.bool(forKey: p + "hideInFullscreenApps") : true
        earMusic = ud.object(forKey: p + "earMusic") != nil ? ud.bool(forKey: p + "earMusic") : true
        earFocus = ud.object(forKey: p + "earFocus") != nil ? ud.bool(forKey: p + "earFocus") : true
        earBurn = ud.object(forKey: p + "earBurn") != nil ? ud.bool(forKey: p + "earBurn") : true
        autoOpenShelfOnDrag = ud.object(forKey: p + "autoOpenShelfOnDrag") != nil ? ud.bool(forKey: p + "autoOpenShelfOnDrag") : true
        defaultTab = HKNotchDefaultTab(rawValue: ud.string(forKey: p + "defaultTab") ?? "") ?? .smart

        var savedTabs = ud.stringArray(forKey: p + "enabledTabs") ?? Self.allTabKeys
        // 一次性迁移旧版偏好：自动为已有用户加上「小夏」幕布首签
        let migrationKey = p + "migratedV2Xiaoxia"
        if !ud.bool(forKey: migrationKey) {
            if !savedTabs.contains("xiaoxia") {
                savedTabs.insert("xiaoxia", at: 0)
                ud.set(savedTabs, forKey: p + "enabledTabs")
            }
            ud.set(true, forKey: migrationKey)
        }
        let filtered = savedTabs.filter { Self.allTabKeys.contains($0) }
        enabledTabs = filtered.isEmpty ? Self.allTabKeys : filtered
    }

    private func save(_ key: String, _ value: Any) {
        d.set(value, forKey: prefix + key)
        onChange?()
    }

    var visibleNotchTabs: [HKNotchTab] {
        let map: [String: HKNotchTab] = [
            "xiaoxia": .xiaoxia,
            "focus": .focus,
            "burn": .burn,
            "shelf": .shelf,
            "music": .music,
        ]
        let list = enabledTabs.compactMap { map[$0] }
        return list.isEmpty ? [.xiaoxia, .focus, .burn, .shelf, .music] : list
    }

    func performHaptic(_ pattern: NSHapticFeedbackManager.FeedbackPattern = .alignment) {
        guard hapticEnabled else { return }
        NSHapticFeedbackManager.defaultPerformer.perform(pattern, performanceTime: .now)
    }

    func toDictionary(moduleEnabled: Bool) -> [String: Any] {
        [
            "enabled": moduleEnabled,
            "triggerMode": triggerMode.rawValue,
            "hoverDelaySec": hoverDelaySec,
            "gestureEnabled": gestureEnabled,
            "hapticEnabled": hapticEnabled,
            "animStyle": animStyle.rawValue,
            "sizePreset": sizePreset.rawValue,
            "albumGlow": albumGlow,
            "screenMode": screenMode.rawValue,
            "hideInFullscreenApps": hideInFullscreenApps,
            "earMusic": earMusic,
            "earFocus": earFocus,
            "earBurn": earBurn,
            "autoOpenShelfOnDrag": autoOpenShelfOnDrag,
            "defaultTab": defaultTab.rawValue,
            "enabledTabs": enabledTabs,
        ]
    }

    func applyPatch(_ patch: [String: Any]) {
        if let v = patch["triggerMode"] as? String, let m = HKNotchTriggerMode(rawValue: v) { triggerMode = m }
        if let v = (patch["hoverDelaySec"] as? NSNumber)?.doubleValue { hoverDelaySec = min(max(v, 0.05), 0.60) }
        if let v = patch["gestureEnabled"] as? Bool { gestureEnabled = v }
        if let v = patch["hapticEnabled"] as? Bool { hapticEnabled = v }
        if let v = patch["animStyle"] as? String, let s = HKNotchAnimStyle(rawValue: v) { animStyle = s }
        if let v = patch["sizePreset"] as? String, let p = HKNotchSizePreset(rawValue: v) { sizePreset = p }
        if let v = patch["albumGlow"] as? Bool { albumGlow = v }
        if let v = patch["screenMode"] as? String, let m = HKNotchScreenMode(rawValue: v) { screenMode = m }
        if let v = patch["hideInFullscreenApps"] as? Bool { hideInFullscreenApps = v }
        if let v = patch["earMusic"] as? Bool { earMusic = v }
        if let v = patch["earFocus"] as? Bool { earFocus = v }
        if let v = patch["earBurn"] as? Bool { earBurn = v }
        if let v = patch["autoOpenShelfOnDrag"] as? Bool { autoOpenShelfOnDrag = v }
        if let v = patch["defaultTab"] as? String, let t = HKNotchDefaultTab(rawValue: v) { defaultTab = t }
        if let arr = patch["enabledTabs"] as? [String] {
            let valid = arr.filter { Self.allTabKeys.contains($0) }
            if !valid.isEmpty { enabledTabs = valid }
        }
    }
}
