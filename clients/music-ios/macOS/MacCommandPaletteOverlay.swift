import AppKit
import SwiftUI

/// macOS 全局 ⌘K Spotlight 级快搜与指令面板：不退出全屏舞台，支持瞬时搜本地曲库（直接播 / 下一首插队）、一键电台与高频桌面指令。
struct MacCommandPaletteOverlay: View {
    @Bindable var store: YinqiStore
    @Bindable var desktop: MacDesktopController
    let onOpenFullSearch: (String, Bool) -> Void
    let onOpenSettings: () -> Void

    @State private var query = ""
    @State private var selectedIndex = 0
    @State private var matchedSongs: [Song] = []
    @FocusState private var inputFocused: Bool

    private var trimmed: String { query.trimmingCharacters(in: .whitespacesAndNewlines) }

    private var entries: [PaletteEntry] {
        var result: [PaletteEntry] = []

        if !trimmed.isEmpty {
            for song in matchedSongs.prefix(6) {
                result.append(.song(song))
            }
            result.append(.action(
                id: "online-search",
                title: "全网搜索「\(trimmed)」",
                subtitle: "直达 YouTube Music / 网易云 / QQ / 酷我全网结果",
                icon: "globe",
                shortcut: "↵",
                perform: {
                    let q = trimmed
                    desktop.showsCommandPalette = false
                    onOpenFullSearch(q, true)
                }
            ))
            result.append(.action(
                id: "full-search",
                title: "在曲库与全网搜索「\(trimmed)」",
                subtitle: "打开完整聚合搜索页",
                icon: "magnifyingglass",
                shortcut: "⌘F",
                perform: {
                    let q = trimmed
                    desktop.showsCommandPalette = false
                    onOpenFullSearch(q, false)
                }
            ))
        }

        let quickActions = buildQuickActions()
        if trimmed.isEmpty {
            result.append(contentsOf: quickActions)
        } else {
            let matched = quickActions.filter { entry in
                entry.searchKeywords.localizedCaseInsensitiveContains(trimmed)
            }
            result.append(contentsOf: matched)
        }

        return result
    }

    var body: some View {
        ZStack {
            Color.black.opacity(0.28)
                .ignoresSafeArea()
                .onTapGesture {
                    desktop.showsCommandPalette = false
                }

            VStack(spacing: 0) {
                HStack(spacing: 10) {
                    Image(systemName: "magnifyingglass")
                        .font(.system(size: 15, weight: .medium))
                        .foregroundStyle(.secondary)

                    TextField("搜曲库歌曲、启动电台或桌面指令…", text: $query)
                        .textFieldStyle(.plain)
                        .font(.system(size: 16))
                        .focused($inputFocused)
                        .onSubmit {
                            executeSelected(playNext: false)
                        }

                    if !query.isEmpty {
                        Button {
                            query = ""
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .font(.system(size: 13))
                                .foregroundStyle(.tertiary)
                        }
                        .buttonStyle(.plain)
                    }

                    Text("ESC")
                        .font(.system(size: 10, weight: .semibold, design: .monospaced))
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 3)
                        .background(Color.primary.opacity(0.06), in: RoundedRectangle(cornerRadius: 5, style: .continuous))
                }
                .padding(.horizontal, 18)
                .padding(.vertical, 14)

                Divider().opacity(0.6)

                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(spacing: 2) {
                            let list = entries
                            if list.isEmpty {
                                Text("没有匹配的曲目或指令")
                                    .font(.callout)
                                    .foregroundStyle(.secondary)
                                    .frame(maxWidth: .infinity)
                                    .padding(.vertical, 36)
                            } else {
                                ForEach(Array(list.enumerated()), id: \.element.id) { idx, entry in
                                    row(entry, isSelected: idx == clampedIndex(in: list))
                                        .id(entry.id)
                                }
                            }
                        }
                        .padding(8)
                    }
                    .frame(maxHeight: 340)
                    .onChange(of: selectedIndex) { _, newValue in
                        let list = entries
                        guard !list.isEmpty else { return }
                        let idx = max(0, min(newValue, list.count - 1))
                        proxy.scrollTo(list[idx].id, anchor: .center)
                    }
                }

                Divider().opacity(0.5)

                HStack(spacing: 14) {
                    Label("回车播放 / 执行", systemImage: "return")
                    Label("点「下一首」不打断当前队列", systemImage: "text.insert")
                    Spacer()
                    Text("⌘K 随时呼出")
                        .foregroundStyle(.tertiary)
                }
                .font(.caption2)
                .foregroundStyle(.secondary)
                .padding(.horizontal, 16)
                .padding(.vertical, 8)
            }
            .frame(width: 560)
            .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 16, style: .continuous)
                    .strokeBorder(Color.primary.opacity(0.12), lineWidth: 0.75)
            )
            .shadow(color: .black.opacity(0.24), radius: 28, y: 12)
            .padding(.bottom, 70)
        }
        .onAppear {
            selectedIndex = 0
            if NSApplication.shared.isActive {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.03) {
                    inputFocused = true
                }
            }
        }
        .onChange(of: query) { _, _ in
            selectedIndex = 0
        }
        .task(id: "\(trimmed)|\(store.catalogRevision)") {
            guard !trimmed.isEmpty else {
                matchedSongs = []
                return
            }
            let fetched = await store.database.searchLocalAsync(query: trimmed, limit: 10)
            guard !Task.isCancelled else { return }
            matchedSongs = fetched.songs
        }
        .onKeyPress(.upArrow) {
            let count = entries.count
            guard count > 0 else { return .ignored }
            selectedIndex = (selectedIndex - 1 + count) % count
            return .handled
        }
        .onKeyPress(.downArrow) {
            let count = entries.count
            guard count > 0 else { return .ignored }
            selectedIndex = (selectedIndex + 1) % count
            return .handled
        }
        .onKeyPress(.escape) {
            desktop.showsCommandPalette = false
            return .handled
        }
    }

    private func clampedIndex(in list: [PaletteEntry]) -> Int {
        guard !list.isEmpty else { return 0 }
        return max(0, min(selectedIndex, list.count - 1))
    }

    private func executeSelected(playNext: Bool) {
        let list = entries
        guard !list.isEmpty else { return }
        let entry = list[clampedIndex(in: list)]
        switch entry {
        case .song(let song):
            if playNext {
                store.player.playNext(song, playSource: "command_palette")
                store.showToast("已排到下一首：\(song.title)")
            } else {
                store.player.replaceQueue([song], at: 0, playSource: "command_palette")
            }
            desktop.showsCommandPalette = false
        case .action(_, _, _, _, _, let perform):
            perform()
        }
    }

    @ViewBuilder
    private func row(_ entry: PaletteEntry, isSelected: Bool) -> some View {
        switch entry {
        case .song(let song):
            HStack(spacing: 10) {
                CoverView(
                    coverID: song.resolvedCoverID,
                    pipeline: store.library.imagePipeline,
                    http: store.library.http,
                    size: 32,
                    cornerRadius: 6,
                    requestPixelSize: 64
                )
                VStack(alignment: .leading, spacing: 2) {
                    Text(song.title)
                        .font(.system(size: 13.5, weight: .medium))
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                    Text(song.album.isEmpty ? song.artist : "\(song.artist) · \(song.album)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                Spacer(minLength: 8)
                Button("下一首") {
                    store.player.playNext(song, playSource: "command_palette")
                    store.showToast("已排到下一首：\(song.title)")
                    desktop.showsCommandPalette = false
                }
                .font(.caption.weight(.medium))
                .foregroundStyle(YinqiTheme.primary)
                .padding(.horizontal, 8)
                .padding(.vertical, 4)
                .background(YinqiTheme.buttonSoft, in: Capsule())
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .background(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(isSelected ? Color.primary.opacity(0.09) : Color.clear)
            )
            .contentShape(Rectangle())
            .onTapGesture {
                store.player.replaceQueue([song], at: 0, playSource: "command_palette")
                desktop.showsCommandPalette = false
            }

        case .action(_, let title, let subtitle, let icon, let shortcut, let perform):
            HStack(spacing: 10) {
                Image(systemName: icon)
                    .font(.system(size: 13.5, weight: .medium))
                    .foregroundStyle(YinqiTheme.primary)
                    .frame(width: 28, height: 28)
                    .background(YinqiTheme.buttonSoft, in: RoundedRectangle(cornerRadius: 7, style: .continuous))
                VStack(alignment: .leading, spacing: 1) {
                    Text(title)
                        .font(.system(size: 13.5, weight: .medium))
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                    if !subtitle.isEmpty {
                        Text(subtitle)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: 8)
                if let shortcut, !shortcut.isEmpty {
                    Text(shortcut)
                        .font(.system(size: 11, weight: .medium, design: .monospaced))
                        .foregroundStyle(.secondary)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .background(
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(isSelected ? Color.primary.opacity(0.09) : Color.clear)
            )
            .contentShape(Rectangle())
            .onTapGesture {
                perform()
            }
        }
    }

    private func buildQuickActions() -> [PaletteEntry] {
        var list: [PaletteEntry] = []

        if let current = store.player.current {
            let starred = store.isStarred(current)
            list.append(.action(
                id: "toggle-like",
                title: starred ? "取消喜欢「\(current.title)」" : "喜欢当前歌曲「\(current.title)」",
                subtitle: current.artist,
                icon: starred ? "heart.slash" : "heart.fill",
                shortcut: "⇧⌘L",
                perform: {
                    store.toggleFavorite(current)
                    desktop.showsCommandPalette = false
                }
            ))
            list.append(.action(
                id: "similar-radio",
                title: "从「\(current.title)」起相似电台",
                subtitle: "根据当前曲目延展风格相似的新队列",
                icon: "dot.radiowaves.left.and.right",
                shortcut: nil,
                perform: {
                    store.playSimilar(to: current)
                    desktop.showsCommandPalette = false
                }
            ))
            list.append(.action(
                id: "cool-current",
                title: "暂时听腻了当前这首",
                subtitle: "给电台发出降温信号，近期少推",
                icon: "snowflake",
                shortcut: nil,
                perform: {
                    store.setSongMoment(current, kind: .cool)
                    desktop.showsCommandPalette = false
                }
            ))
        }

        list.append(.action(
            id: "desktop-lyrics",
            title: desktop.showsDesktopLyrics ? "隐藏桌面悬浮歌词" : "开启桌面悬浮歌词",
            subtitle: "全空间置顶无框逐句歌词（支持点击穿透锁定）",
            icon: "captions.bubble",
            shortcut: "⌥⌘L",
            perform: {
                desktop.toggleDesktopLyrics(store: store)
                desktop.showsCommandPalette = false
            }
        ))

        if let handoff = store.remoteHandoff {
            list.append(.action(
                id: "accept-handoff",
                title: "无缝接力「\(handoff.resolvedTitle)」",
                subtitle: "从 \(handoff.deviceLabel) 续播并自动暂停对端",
                icon: "laptopcomputer.and.iphone",
                shortcut: nil,
                perform: {
                    store.acceptRemoteHandoff()
                    desktop.showsCommandPalette = false
                }
            ))
        }

        let stations: [(id: String, name: String, desc: String, icon: String)] = [
            ("personal", "私人漫游电台", "按你的品味与近期手感混合编排", "sparkles"),
            ("familiar", "常听好歌电台", "熟悉安心的老朋友轮播", "heart.text.square"),
            ("discovery", "探索新声电台", "少听但契合口味的新曲目", "safari"),
            ("night", "深夜静谧电台", "低能量沉静氛围", "moon.stars"),
            ("work", "专注工作电台", "稳定节奏不打断思绪", "desktopcomputer"),
            ("morning", "晨间唤醒电台", "轻快明朗开场", "sunrise")
        ]
        for st in stations {
            list.append(.action(
                id: "station-\(st.id)",
                title: "播放\(st.name)",
                subtitle: st.desc,
                icon: st.icon,
                shortcut: nil,
                perform: {
                    store.startRadio(stationID: st.id, title: st.name)
                    desktop.showsCommandPalette = false
                }
            ))
        }

        list.append(.action(
            id: "shortcuts-cheatsheet",
            title: "快捷键一览",
            subtitle: "查看与自定义 Tone 播放、画室舞台与页面导航快捷键",
            icon: "keyboard",
            shortcut: desktop.shortcuts.displayLabel(for: .globalShortcutsHelp),
            perform: {
                desktop.showsCommandPalette = false
                withAnimation(.easeOut(duration: 0.14)) {
                    desktop.showsShortcutsSheet = true
                }
            }
        ))

        list.append(.action(
            id: "open-settings",
            title: "打开偏好设置与少放列表",
            subtitle: "管理响度均衡、快捷键、离线缓存与恢复忽略曲目",
            icon: "gearshape",
            shortcut: "⌘,",
            perform: {
                desktop.showsCommandPalette = false
                onOpenSettings()
            }
        ))

        return list
    }
}

private enum PaletteEntry: Identifiable {
    case song(Song)
    case action(
        id: String,
        title: String,
        subtitle: String,
        icon: String,
        shortcut: String?,
        perform: @MainActor () -> Void
    )

    var id: String {
        switch self {
        case .song(let s): return "song:\(s.id)"
        case .action(let id, _, _, _, _, _): return "action:\(id)"
        }
    }

    var searchKeywords: String {
        switch self {
        case .song(let s): return "\(s.title) \(s.artist) \(s.album)"
        case .action(_, let title, let subtitle, _, _, _): return "\(title) \(subtitle)"
        }
    }
}
