import AppKit
import SwiftUI

// MARK: - Canonical Shortcut Chord Representation (Hakoniwa Parity + CJK IME KeyCode Resilience)

enum MacShortcutChord {
    /// Physical US-ANSI virtual keyCode fallback so single-key shortcuts continue working when Chinese/Japanese IME is active outside text inputs.
    static let ansiKeyCodeToToken: [UInt16: String] = [
        0: "a", 1: "s", 2: "d", 3: "f", 4: "h", 5: "g", 6: "z", 7: "x", 8: "c", 9: "v",
        11: "b", 12: "q", 13: "w", 14: "e", 15: "r", 16: "y", 17: "t",
        18: "1", 19: "2", 20: "3", 21: "4", 22: "6", 23: "5", 24: "=", 25: "9", 26: "7", 27: "-", 28: "8", 29: "0",
        30: "]", 31: "o", 32: "u", 33: "[", 34: "i", 35: "p",
        37: "l", 38: "j", 39: "'", 40: "k", 41: ";", 42: "\\", 43: ",", 44: "/", 45: "n", 46: "m", 47: ".",
        49: " ", 50: "`", 51: "Backspace", 53: "Escape",
        117: "Delete",
        123: "ArrowLeft", 124: "ArrowRight", 125: "ArrowDown", 126: "ArrowUp",
    ]

    private static let modifierOnlyKeyCodes: Set<UInt16> = [54, 55, 56, 57, 58, 59, 60, 61, 62, 63]
    private static let relevantModifiers: NSEvent.ModifierFlags = [.command, .control, .option, .shift]

    /// Extracts canonical chord string from raw key event fields (pure, unit-testable without NSEvent).
    /// Returns `nil` for modifier-only keys or unmappable inputs.
    static func canonicalChord(
        keyCode: UInt16,
        characters: String?,
        charactersIgnoringModifiers: String?,
        modifiers: NSEvent.ModifierFlags
    ) -> String? {
        if modifierOnlyKeyCodes.contains(keyCode) { return nil }
        let mods = modifiers.intersection(relevantModifiers)

        // Special shift-composed bare `?` (works on US/JIS/CJK IME layouts without colliding with `/`).
        if mods == [.shift],
           (characters == "?" || characters == "？" || charactersIgnoringModifiers == "?" || keyCode == 44) {
            return "?"
        }

        guard let key = resolveKeyToken(
            keyCode: keyCode,
            charactersIgnoringModifiers: charactersIgnoringModifiers
        ) else {
            return nil
        }

        return compose(key: key, modifiers: mods)
    }

    static func canonicalChord(from event: NSEvent) -> String? {
        canonicalChord(
            keyCode: event.keyCode,
            characters: event.characters,
            charactersIgnoringModifiers: event.charactersIgnoringModifiers,
            modifiers: event.modifierFlags
        )
    }

    /// Generates a bindable chord from a key capture event in Settings.
    /// Escape cancels capture (`nil`); pure Option+key without Command/Control is disallowed to avoid macOS dead-key conflicts.
    static func captureChord(
        keyCode: UInt16,
        characters: String?,
        charactersIgnoringModifiers: String?,
        modifiers: NSEvent.ModifierFlags
    ) -> String? {
        if keyCode == 53 || modifierOnlyKeyCodes.contains(keyCode) { return nil }
        let mods = modifiers.intersection(relevantModifiers)
        if mods.contains(.option), !mods.contains(.command), !mods.contains(.control) {
            return nil
        }
        return canonicalChord(
            keyCode: keyCode,
            characters: characters,
            charactersIgnoringModifiers: charactersIgnoringModifiers,
            modifiers: mods
        )
    }

    static func captureChord(from event: NSEvent) -> String? {
        captureChord(
            keyCode: event.keyCode,
            characters: event.characters,
            charactersIgnoringModifiers: event.charactersIgnoringModifiers,
            modifiers: event.modifierFlags
        )
    }

    static func matches(
        chord: String,
        keyCode: UInt16,
        characters: String?,
        charactersIgnoringModifiers: String?,
        modifiers: NSEvent.ModifierFlags
    ) -> Bool {
        guard !chord.isEmpty else { return false }
        guard let actual = canonicalChord(
            keyCode: keyCode,
            characters: characters,
            charactersIgnoringModifiers: charactersIgnoringModifiers,
            modifiers: modifiers
        ) else {
            return false
        }
        return actual == chord
    }

    static func matches(chord: String, event: NSEvent) -> Bool {
        matches(
            chord: chord,
            keyCode: event.keyCode,
            characters: event.characters,
            charactersIgnoringModifiers: event.charactersIgnoringModifiers,
            modifiers: event.modifierFlags
        )
    }

    /// Returns true if the chord carries Command or Control (safe to trigger global commands even while focused in a text field, provided IME is not composing).
    static func isCommandModified(_ chord: String) -> Bool {
        chord.contains("mod+") || chord.contains("ctrl+")
    }

    /// Formats a stored canonical chord into a crisp macOS keycap string.
    static func displayLabel(for chord: String) -> String {
        guard !chord.isEmpty else { return "未设置" }
        var rest = chord
        var prefix = ""
        if rest.hasPrefix("ctrl+") { prefix += "⌃"; rest.removeFirst(5) }
        if rest.hasPrefix("opt+") { prefix += "⌥"; rest.removeFirst(4) }
        if rest.hasPrefix("mod+") {
            rest.removeFirst(4)
            if rest.hasPrefix("shift+") {
                prefix += "⇧"
                rest.removeFirst(6)
            }
            prefix += "⌘"
        } else if rest.hasPrefix("shift+") {
            prefix += "⇧"
            rest.removeFirst(6)
        }

        let keyLabel: String
        switch rest {
        case " ": keyLabel = "空格"
        case "Escape": keyLabel = "Esc"
        case "Backspace": keyLabel = "⌫"
        case "Delete": keyLabel = "⌦"
        case "ArrowLeft": keyLabel = "←"
        case "ArrowRight": keyLabel = "→"
        case "ArrowUp": keyLabel = "↑"
        case "ArrowDown": keyLabel = "↓"
        default:
            if rest.count == 1, let first = rest.first, first.isASCII, first.isLetter {
                keyLabel = rest.uppercased()
            } else {
                keyLabel = rest
            }
        }
        return prefix + keyLabel
    }

    private static func resolveKeyToken(keyCode: UInt16, charactersIgnoringModifiers: String?) -> String? {
        // Always prioritize non-printable / control keys by physical keyCode.
        switch keyCode {
        case 53: return "Escape"
        case 49: return " "
        case 51: return "Backspace"
        case 117: return "Delete"
        case 123: return "ArrowLeft"
        case 124: return "ArrowRight"
        case 125: return "ArrowDown"
        case 126: return "ArrowUp"
        default: break
        }

        // Respect active Latin keyboard layouts (QWERTY/Dvorak/Colemak/JIS) when printable ASCII is present.
        if let raw = charactersIgnoringModifiers, raw.count == 1,
           let scalar = raw.unicodeScalars.first,
           scalar.value >= 0x21 && scalar.value <= 0x7E {
            return raw.lowercased()
        }

        // Fallback to physical ANSI keyCode for CJK IME (where `charactersIgnoringModifiers` may be `「」「，」「。」` or empty).
        return ansiKeyCodeToToken[keyCode]
    }

    private static func compose(key: String, modifiers: NSEvent.ModifierFlags) -> String {
        var parts: [String] = []
        if modifiers.contains(.control) { parts.append("ctrl") }
        if modifiers.contains(.option) { parts.append("opt") }
        if modifiers.contains(.command) { parts.append("mod") }
        if modifiers.contains(.shift) { parts.append("shift") }
        parts.append(key)
        return parts.joined(separator: "+")
    }
}

// MARK: - Shortcut Definitions (1:1 Hakoniwa Music + Shell Parity)

enum MacShortcutGroup: String, CaseIterable, Identifiable {
    case playback = "播放控制"
    case stage = "画室舞台"
    case global = "导航与全局"
    case pages = "页面切换"

    var id: String { rawValue }
}

enum MacShortcutAction: String, CaseIterable, Identifiable {
    // 播放控制（箱庭听歌页核心键位）
    case musicPlay = "music.play"
    case musicSeekBack = "music.seek_back"
    case musicSeekFwd = "music.seek_fwd"
    case musicLyrics = "music.lyrics"
    case musicQueue = "music.queue"
    case musicToggleSub = "music.toggle_sub"

    // 画室舞台（箱庭清爽听歌 & 曲绘舞台键位）
    case musicArtPrev = "music.art_prev"
    case musicArtNext = "music.art_next"
    case musicStageLayout = "music.stage_layout"
    case musicZen = "music.zen"
    case musicLyricSide = "music.lyric_side"

    // 导航与全局（箱庭外壳键位）
    case globalSearch = "global.search"
    case globalBack = "global.back"
    case globalFullscreen = "global.fullscreen"
    case globalShortcutsHelp = "global.shortcuts_help"

    // 页面切换（箱庭 1~9 数字直达）
    case navListen = "nav.listen"
    case navDiscover = "nav.discover"
    case navSearch = "nav.search"
    case navRecent = "nav.recent"
    case navFavorites = "nav.favorites"
    case navAlbums = "nav.albums"
    case navArtists = "nav.artists"
    case navAllSongs = "nav.allSongs"
    case navGallery = "nav.gallery"

    var id: String { rawValue }

    var group: MacShortcutGroup {
        switch self {
        case .musicPlay, .musicSeekBack, .musicSeekFwd, .musicLyrics, .musicQueue, .musicToggleSub:
            .playback
        case .musicArtPrev, .musicArtNext, .musicStageLayout, .musicZen, .musicLyricSide:
            .stage
        case .globalSearch, .globalBack, .globalFullscreen, .globalShortcutsHelp:
            .global
        case .navListen, .navDiscover, .navSearch, .navRecent, .navFavorites, .navAlbums, .navArtists, .navAllSongs, .navGallery:
            .pages
        }
    }

    var label: String {
        switch self {
        case .musicPlay: "播放 / 暂停"
        case .musicSeekBack: "退 5 秒"
        case .musicSeekFwd: "进 5 秒"
        case .musicLyrics: "歌词"
        case .musicQueue: "播放列表"
        case .musicToggleSub: "显示 / 隐藏译文"
        case .musicArtPrev: "上一张曲绘"
        case .musicArtNext: "下一张曲绘"
        case .musicStageLayout: "切换舞台版式"
        case .musicZen: "纯享隐退 / 显示界面"
        case .musicLyricSide: "歌词换侧（左 / 右）"
        case .globalSearch: "搜歌"
        case .globalBack: "回到上一层"
        case .globalFullscreen: "全屏"
        case .globalShortcutsHelp: "快捷键一览"
        case .navListen: "主页"
        case .navDiscover: "发现"
        case .navSearch: "搜索"
        case .navRecent: "最近常听"
        case .navFavorites: "喜欢的歌曲"
        case .navAlbums: "专辑"
        case .navArtists: "艺人"
        case .navAllSongs: "歌曲"
        case .navGallery: "曲绘画册"
        }
    }

    var hint: String {
        switch self {
        case .musicPlay: "任意页面非输入态直接播放或暂停"
        case .musicSeekBack: "支持长按连发；不占用 ← / →"
        case .musicSeekFwd: "支持长按连发；不占用 ← / →"
        case .musicLyrics: "浏览态开关右侧歌词栏；画室舞台显示/隐藏歌词"
        case .musicQueue: "浏览态开关右侧队列栏；舞台态开关队列抽屉"
        case .musicToggleSub: "在画室舞台与歌词侧栏同步切换中文译文"
        case .musicArtPrev: "本曲有多张曲绘或故事分幕时无遮挡切上一张"
        case .musicArtNext: "本曲有多张曲绘或故事分幕时无遮挡切下一张"
        case .musicStageLayout: "画室舞台在侧栏 / 纵排诗笺 / 展廊纯赏之间切换"
        case .musicZen: "画室舞台立即收起或呼出顶栏与底栏"
        case .musicLyricSide: "手动把歌词移到画作另一侧，按当前曲绘记住"
        case .globalSearch: "跳到搜索页并聚焦输入框（也可按 ⌘F / ⌘K）"
        case .globalBack: "先关掉打开的浮层或抽屉，再退回曲库或上一页"
        case .globalFullscreen: "进出全屏窗口（系统 ⌃⌘F 同时可用）"
        case .globalShortcutsHelp: "随时弹出所有快捷键对照表"
        case .navListen, .navDiscover, .navSearch, .navRecent, .navFavorites, .navAlbums, .navArtists, .navAllSongs, .navGallery:
            ""
        }
    }

    var defaultChord: String {
        switch self {
        case .musicPlay: " "
        case .musicSeekBack: "["
        case .musicSeekFwd: "]"
        case .musicLyrics: "l"
        case .musicQueue: "q"
        case .musicToggleSub: "t"
        case .musicArtPrev: ","
        case .musicArtNext: "."
        case .musicStageLayout: "v"
        case .musicZen: "h"
        case .musicLyricSide: "s"
        case .globalSearch: "/"
        case .globalBack: "Escape"
        case .globalFullscreen: "mod+shift+f"
        case .globalShortcutsHelp: "?"
        case .navListen: "1"
        case .navDiscover: "2"
        case .navSearch: "3"
        case .navRecent: "4"
        case .navFavorites: "5"
        case .navAlbums: "6"
        case .navArtists: "7"
        case .navAllSongs: "8"
        case .navGallery: "9"
        }
    }

    /// True if holding the key down should fire repeatedly (seek / artwork browse).
    var allowsKeyRepeat: Bool {
        switch self {
        case .musicSeekBack, .musicSeekFwd, .musicArtPrev, .musicArtNext:
            true
        default:
            false
        }
    }

    var sidebarTarget: MacSidebarItem? {
        switch self {
        case .navListen: .listen
        case .navDiscover: .discover
        case .navSearch: .search
        case .navRecent: .recent
        case .navFavorites: .favorites
        case .navAlbums: .albums
        case .navArtists: .artists
        case .navAllSongs: .allSongs
        case .navGallery: .gallery
        default: nil
        }
    }

    static let navActions: [MacShortcutAction] = [
        .navListen, .navDiscover, .navSearch, .navRecent, .navFavorites,
        .navAlbums, .navArtists, .navAllSongs, .navGallery
    ]
}

struct MacFixedShortcutItem: Identifiable {
    let id: String
    let label: String
    let hint: String
    let displayKey: String
}

enum MacShortcutConflictError: LocalizedError, Equatable {
    case occupied(by: String)

    var errorDescription: String? {
        switch self {
        case .occupied(let owner):
            "已占用：\(owner)"
        }
    }
}

// MARK: - Observable Shortcut Store

@MainActor
@Observable
final class MacShortcutStore {
    static let storageKey = "yinqi.mac.shortcuts.v1"

    /// Reserved system / menu-bar chords that customizable shortcuts cannot steal.
    static let reservedChords: [String: String] = [
        "mod+q": "退出 Tone",
        "mod+w": "关闭窗口",
        "mod+h": "隐藏 Tone",
        "mod+m": "最小化窗口",
        "mod+,": "偏好设置",
        "mod+k": "快搜与指令面板",
        "mod+f": "搜索",
        "mod+l": "画室舞台 / 回到曲库",
        "mod+shift+l": "喜欢当前歌曲",
        "opt+mod+l": "桌面悬浮歌词",
        "opt+mod+shift+l": "锁定悬浮歌词穿透",
        "opt+mod+u": "播放队列",
        "mod+ArrowRight": "下一首",
        "mod+ArrowLeft": "上一首",
        "mod+shift+ArrowRight": "向前 10 秒",
        "mod+shift+ArrowLeft": "向后 10 秒",
        "mod+ArrowUp": "调高音量",
        "mod+ArrowDown": "调低音量",
        "mod+c": "复制",
        "mod+v": "粘贴",
        "mod+x": "剪切",
        "mod+a": "全选",
        "mod+z": "撤销",
    ]

    static let fixedQuickLookItems: [MacFixedShortcutItem] = [
        .init(id: "ql.arrows", label: "切换上一张 / 下一张", hint: "曲绘速览与画室舞台均可用", displayKey: "← / →"),
        .init(id: "ql.pin", label: "设为主封面 / 取消主封面", hint: "曲绘速览打开时生效", displayKey: "P"),
        .init(id: "ql.archive", label: "归档隐藏当前曲绘", hint: "曲绘速览打开时生效", displayKey: "⌫"),
        .init(id: "ql.delete", label: "永久删除当前曲绘", hint: "曲绘速览打开时生效（会二次确认）", displayKey: "⇧⌫"),
    ]

    static let fixedMenuItems: [MacFixedShortcutItem] = [
        .init(id: "menu.palette", label: "快搜与指令面板", hint: "随时搜本地曲库、电台与桌面指令", displayKey: "⌘K"),
        .init(id: "menu.stage", label: "画室舞台 / 回到曲库", hint: "不中断播放自由进出舞台", displayKey: "⌘L"),
        .init(id: "menu.search", label: "搜索", hint: "打开完整聚合搜索页", displayKey: "⌘F"),
        .init(id: "menu.track", label: "上一首 / 下一首", hint: "全局切歌", displayKey: "⌘← / ⌘→"),
        .init(id: "menu.seek10", label: "向后 / 向前 10 秒", hint: "大步跳转进度", displayKey: "⇧⌘← / ⇧⌘→"),
        .init(id: "menu.vol", label: "调高 / 调低音量", hint: "每次增减 10%", displayKey: "⌘↑ / ⌘↓"),
        .init(id: "menu.like", label: "喜欢当前歌曲", hint: "切换红心收藏", displayKey: "⇧⌘L"),
        .init(id: "menu.desklyrics", label: "桌面悬浮歌词", hint: "⌥⇧⌘L 锁定点击穿透", displayKey: "⌥⌘L"),
        .init(id: "menu.queue", label: "播放队列（菜单键）", hint: "与 Q 键效果一致", displayKey: "⌥⌘U"),
        .init(id: "menu.settings", label: "偏好设置", hint: "含快捷键自定义", displayKey: "⌘,"),
    ]

    @ObservationIgnored private let defaults: UserDefaults
    private var overrides: [String: String] = [:]

    /// True while Settings is actively capturing a replacement shortcut key.
    var isCapturing = false

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        self.overrides = Self.loadOverrides(from: defaults)
    }

    private static func loadOverrides(from defaults: UserDefaults) -> [String: String] {
        guard let data = defaults.data(forKey: storageKey),
              let decoded = try? JSONDecoder().decode([String: String].self, from: data) else {
            return [:]
        }
        let validIDs = Set(MacShortcutAction.allCases.map(\.rawValue))
        return decoded.filter { validIDs.contains($0.key) }
    }

    private func persist() {
        if overrides.isEmpty {
            defaults.removeObject(forKey: Self.storageKey)
        } else if let data = try? JSONEncoder().encode(overrides) {
            defaults.set(data, forKey: Self.storageKey)
        }
    }

    private func resolvedMap(using custom: [String: String]) -> [MacShortcutAction: String] {
        let takenByCustom = Set(custom.values.filter { !$0.isEmpty })
        var result: [MacShortcutAction: String] = [:]
        for action in MacShortcutAction.allCases {
            if let override = custom[action.rawValue] {
                result[action] = override
            } else if takenByCustom.contains(action.defaultChord) {
                result[action] = ""
            } else {
                result[action] = action.defaultChord
            }
        }
        return result
    }

    func chord(for action: MacShortcutAction) -> String {
        resolvedMap(using: overrides)[action] ?? ""
    }

    func displayLabel(for action: MacShortcutAction) -> String {
        MacShortcutChord.displayLabel(for: chord(for: action))
    }

    func hintSuffix(for action: MacShortcutAction) -> String {
        let c = chord(for: action)
        return c.isEmpty ? "" : " (\(MacShortcutChord.displayLabel(for: c)))"
    }

    func isModified(_ action: MacShortcutAction) -> Bool {
        overrides[action.rawValue] != nil
    }

    func findConflict(chord: String, excluding action: MacShortcutAction) -> String? {
        guard !chord.isEmpty else { return nil }
        if let reserved = Self.reservedChords[chord] {
            return reserved
        }
        let resolved = resolvedMap(using: overrides)
        for other in MacShortcutAction.allCases where other != action {
            if resolved[other] == chord {
                return other.label
            }
        }
        return nil
    }

    @discardableResult
    func setChord(_ chord: String, for action: MacShortcutAction) -> Result<Void, MacShortcutConflictError> {
        if let owner = findConflict(chord: chord, excluding: action) {
            return .failure(.occupied(by: owner))
        }
        if chord == action.defaultChord {
            overrides.removeValue(forKey: action.rawValue)
        } else {
            overrides[action.rawValue] = chord
        }
        persist()
        return .success(())
    }

    @discardableResult
    func reset(_ action: MacShortcutAction) -> Result<Void, MacShortcutConflictError> {
        setChord(action.defaultChord, for: action)
    }

    func clear(_ action: MacShortcutAction) {
        overrides[action.rawValue] = ""
        persist()
    }

    func resetAll() {
        overrides.removeAll()
        persist()
    }

    func matches(_ event: NSEvent, action: MacShortcutAction) -> Bool {
        let bound = chord(for: action)
        guard !bound.isEmpty else { return false }
        return MacShortcutChord.matches(chord: bound, event: event)
    }

    func matches(
        action: MacShortcutAction,
        keyCode: UInt16,
        characters: String?,
        charactersIgnoringModifiers: String?,
        modifiers: NSEvent.ModifierFlags
    ) -> Bool {
        let bound = chord(for: action)
        guard !bound.isEmpty else { return false }
        return MacShortcutChord.matches(
            chord: bound,
            keyCode: keyCode,
            characters: characters,
            charactersIgnoringModifiers: charactersIgnoringModifiers,
            modifiers: modifiers
        )
    }

    func matchingAction(
        for event: NSEvent,
        in candidates: [MacShortcutAction]
    ) -> MacShortcutAction? {
        for action in candidates where matches(event, action: action) {
            return action
        }
        return nil
    }
}

// MARK: - Stage & QuickLook Shortcut Dispatch Actions

enum MacArtStageShortcutCommand: Equatable {
    case stepArt(Int)
    case cyclePosture
    case toggleZen
    case flipLyricSide
    case toggleStageLyrics
    case toggleQueueDrawer
}

enum MacArtQuickLookShortcutCommand: Equatable {
    case step(Int)
    case toggleCoverPin
    case archiveCurrent
    case requestDeleteCurrent
}

// MARK: - Settings: Customizable Shortcuts Panel (Hakoniwa `space-shortcuts.js` Parity)

struct MacShortcutsSettingsView: View {
    @Bindable var shortcuts: MacShortcutStore
    @State private var capturingAction: MacShortcutAction? = nil
    @State private var conflictMessage: String? = nil
    @State private var captureMonitor: Any? = nil

    var body: some View {
        Form {
            Section {
                HStack(spacing: 10) {
                    Text("点右侧键帽按下新键即可修改，Esc 取消；仅保存在本机。")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Button("全部恢复默认") {
                        stopCapture()
                        shortcuts.resetAll()
                        conflictMessage = nil
                    }
                    .controlSize(.small)
                }

                if let conflictMessage {
                    HStack(spacing: 6) {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .font(.caption)
                            .foregroundStyle(YinqiTheme.amber)
                        Text(conflictMessage)
                            .font(.caption.weight(.medium))
                            .foregroundStyle(YinqiTheme.amber)
                        Spacer()
                        Button {
                            self.conflictMessage = nil
                        } label: {
                            Image(systemName: "xmark")
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                        }
                        .buttonStyle(.plain)
                    }
                }
            }

            ForEach(MacShortcutGroup.allCases) { group in
                let actions = MacShortcutAction.allCases.filter { $0.group == group }
                Section(group.rawValue) {
                    ForEach(actions) { action in
                        shortcutRow(for: action)
                    }
                }
            }

            Section("曲绘速览（固定）") {
                ForEach(MacShortcutStore.fixedQuickLookItems) { item in
                    fixedRow(item)
                }
            }

            Section("系统菜单组合键（固定）") {
                ForEach(MacShortcutStore.fixedMenuItems) { item in
                    fixedRow(item)
                }
            }
        }
        .formStyle(.grouped)
        .onDisappear {
            stopCapture()
        }
    }

    private func shortcutRow(for action: MacShortcutAction) -> some View {
        let chord = shortcuts.chord(for: action)
        let isCapturing = capturingAction == action
        let modified = shortcuts.isModified(action)

        return HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(action.label)
                        .font(.system(size: 13, weight: .medium))
                    if modified {
                        Text("已改")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(YinqiTheme.amber)
                            .padding(.horizontal, 5)
                            .padding(.vertical, 1)
                            .background(YinqiTheme.amber.opacity(0.14), in: Capsule())
                    }
                }
                if !action.hint.isEmpty {
                    Text(action.hint)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            Spacer(minLength: 8)

            HStack(spacing: 6) {
                if modified {
                    Button("默认") {
                        stopCapture()
                        switch shortcuts.reset(action) {
                        case .success:
                            conflictMessage = nil
                        case .failure(let err):
                            conflictMessage = err.localizedDescription
                        }
                    }
                    .buttonStyle(.borderless)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                }

                if !chord.isEmpty {
                    Button("取消") {
                        stopCapture()
                        shortcuts.clear(action)
                        conflictMessage = nil
                    }
                    .buttonStyle(.borderless)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                }

                Button {
                    if isCapturing {
                        stopCapture()
                    } else {
                        startCapture(for: action)
                    }
                } label: {
                    Text(isCapturing ? "按下新键…" : MacShortcutChord.displayLabel(for: chord))
                        .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(isCapturing ? YinqiTheme.amber : (chord.isEmpty ? YinqiTheme.tertiary : YinqiTheme.primary))
                        .frame(minWidth: 58)
                        .padding(.horizontal, 9)
                        .padding(.vertical, 4)
                        .background(
                            RoundedRectangle(cornerRadius: 6, style: .continuous)
                                .fill(isCapturing ? YinqiTheme.amber.opacity(0.14) : Color.primary.opacity(0.06))
                        )
                        .overlay(
                            RoundedRectangle(cornerRadius: 6, style: .continuous)
                                .strokeBorder(isCapturing ? YinqiTheme.amber : Color.primary.opacity(0.12), lineWidth: isCapturing ? 1.2 : 0.6)
                        )
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.vertical, 1)
    }

    private func fixedRow(_ item: MacFixedShortcutItem) -> some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text(item.label)
                    .font(.system(size: 13, weight: .medium))
                if !item.hint.isEmpty {
                    Text(item.hint)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            Spacer(minLength: 8)
            Text(item.displayKey)
                .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                .foregroundStyle(.secondary)
                .padding(.horizontal, 9)
                .padding(.vertical, 4)
                .background(Color.primary.opacity(0.04), in: RoundedRectangle(cornerRadius: 6, style: .continuous))
        }
        .padding(.vertical, 1)
    }

    private func startCapture(for action: MacShortcutAction) {
        stopCapture()
        capturingAction = action
        conflictMessage = nil
        shortcuts.isCapturing = true
        captureMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            MainActor.assumeIsolated {
                // Escape cancels capture without closing Settings sheet/window.
                if event.keyCode == 53 {
                    stopCapture()
                    return
                }
                guard let captured = MacShortcutChord.captureChord(from: event) else {
                    return
                }
                switch shortcuts.setChord(captured, for: action) {
                case .success:
                    conflictMessage = nil
                case .failure(let err):
                    conflictMessage = err.localizedDescription
                }
                stopCapture()
            }
            return nil
        }
    }

    private func stopCapture() {
        if let monitor = captureMonitor {
            NSEvent.removeMonitor(monitor)
            captureMonitor = nil
        }
        capturingAction = nil
        shortcuts.isCapturing = false
    }
}

// MARK: - Floating `?` Shortcuts Cheatsheet Overlay

struct MacShortcutsCheatsheetOverlay: View {
    @Bindable var shortcuts: MacShortcutStore
    let onCustomize: () -> Void
    let onDismiss: () -> Void

    var body: some View {
        ZStack {
            Color.black.opacity(0.32)
                .ignoresSafeArea()
                .onTapGesture(perform: onDismiss)

            VStack(spacing: 0) {
                HStack(spacing: 10) {
                    Image(systemName: "keyboard")
                        .font(.system(size: 15, weight: .medium))
                        .foregroundStyle(YinqiTheme.amber)
                    Text("快捷键一览")
                        .font(.system(size: 15.5, weight: .semibold))
                    Spacer()
                    Button("自定义键位…") {
                        onDismiss()
                        onCustomize()
                    }
                    .buttonStyle(.plain)
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(YinqiTheme.primary.opacity(0.82))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(Color.primary.opacity(0.07), in: Capsule())

                    Button(action: onDismiss) {
                        Image(systemName: "xmark")
                            .font(.system(size: 11, weight: .semibold))
                            .foregroundStyle(.secondary)
                            .frame(width: 26, height: 26)
                            .background(Color.primary.opacity(0.06), in: Circle())
                    }
                    .buttonStyle(.plain)
                    .help("关闭 (Esc 或 ?)")
                }
                .padding(.horizontal, 20)
                .padding(.vertical, 14)

                Divider().opacity(0.5)

                ScrollView {
                    HStack(alignment: .top, spacing: 26) {
                        VStack(alignment: .leading, spacing: 18) {
                            customGroupSection(.playback)
                            customGroupSection(.stage)
                            fixedSection("曲绘速览", items: MacShortcutStore.fixedQuickLookItems)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)

                        VStack(alignment: .leading, spacing: 18) {
                            customGroupSection(.global)
                            customGroupSection(.pages)
                            fixedSection("系统菜单", items: MacShortcutStore.fixedMenuItems)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .padding(20)
                }
                .frame(maxHeight: 460)

                Divider().opacity(0.45)

                HStack {
                    Text("与箱庭听歌键位一致；输入框聚焦或使用中文输入法选字时自动让路")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Text("按 ? 或 Esc 关闭")
                        .font(.caption2)
                        .foregroundStyle(.tertiary)
                }
                .padding(.horizontal, 20)
                .padding(.vertical, 9)
            }
            .frame(width: 680)
            .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .strokeBorder(Color.primary.opacity(0.12), lineWidth: 0.75)
            )
            .shadow(color: .black.opacity(0.28), radius: 30, y: 12)
        }
    }

    private func customGroupSection(_ group: MacShortcutGroup) -> some View {
        let actions = MacShortcutAction.allCases.filter { $0.group == group }
        return VStack(alignment: .leading, spacing: 7) {
            Text(group.rawValue)
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(.secondary)
            ForEach(actions) { action in
                let chord = shortcuts.chord(for: action)
                HStack(spacing: 8) {
                    Text(action.label)
                        .font(.system(size: 12.5))
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                    Spacer(minLength: 6)
                    keycap(chord.isEmpty ? "未设" : MacShortcutChord.displayLabel(for: chord), muted: chord.isEmpty)
                }
            }
        }
    }

    private func fixedSection(_ title: String, items: [MacFixedShortcutItem]) -> some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(title)
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(.secondary)
            ForEach(items) { item in
                HStack(spacing: 8) {
                    Text(item.label)
                        .font(.system(size: 12.5))
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                    Spacer(minLength: 6)
                    keycap(item.displayKey, muted: false)
                }
            }
        }
    }

    private func keycap(_ label: String, muted: Bool) -> some View {
        Text(label)
            .font(.system(size: 11, weight: .semibold, design: .monospaced))
            .foregroundStyle(muted ? YinqiTheme.tertiary : YinqiTheme.secondary)
            .padding(.horizontal, 7)
            .padding(.vertical, 2.5)
            .background(Color.primary.opacity(0.06), in: RoundedRectangle(cornerRadius: 5, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 5, style: .continuous)
                    .strokeBorder(Color.primary.opacity(0.10), lineWidth: 0.5)
            )
    }
}
