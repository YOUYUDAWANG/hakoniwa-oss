import AppKit
import SwiftUI

/// 全局统一搜索面板（⌘K）：一处输入同时给出「影库秒播 + 本周追番 + 全网探索（一键入库）+ 磁力/115 直链解析」。
struct CinemaCommandPalette: View {
    @Environment(CinemaStore.self) private var store

    @State private var query = ""
    @State private var libraryHits: [CinemaCard] = []
    @State private var exploreHits: [ExploreTitle] = []
    @State private var loadingLibrary = false
    @State private var loadingExplore = false
    @State private var selectedIndex = 0
    @State private var searchTask: Task<Void, Never>?
    @State private var keyMonitor: Any?
    @FocusState private var fieldFocused: Bool

    private enum PaletteEntry: Identifiable {
        case directLink(String)
        case library(CinemaCard)
        case schedule(CinemaScheduleItem)
        case explore(ExploreTitle)
        case exploreShortcut(ExploreKind, String)

        var id: String {
            switch self {
            case let .directLink(raw): return "link|\(raw)"
            case let .library(c): return "lib|\(c.id)"
            case let .schedule(s): return "sch|\(s.id)"
            case let .explore(t): return "exp|\(t.path)"
            case let .exploreShortcut(k, q): return "go|\(k.rawValue)|\(q)"
            }
        }
    }

    private var trimmed: String {
        query.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var scheduleHits: [CinemaScheduleItem] {
        guard !trimmed.isEmpty, let sc = store.schedule else { return [] }
        let all = ScheduleView.searchItems(sc)
        return Array(ScheduleView.filterAndSort(items: all, query: trimmed, filter: .all).prefix(4))
    }

    private var entries: [PaletteEntry] {
        if trimmed.isEmpty {
            return Array(store.continueItems.prefix(6)).map { .library($0) }
        }
        var list: [PaletteEntry] = []
        if CinemaStore.isDirectMediaLink(trimmed) {
            list.append(.directLink(trimmed))
        }
        list += libraryHits.prefix(6).map { .library($0) }
        list += scheduleHits.map { .schedule($0) }
        let existingIds = Set(libraryHits.compactMap { $0.id })
        list += exploreHits.filter { $0.embyId.map { !existingIds.contains($0) } ?? true }.prefix(6).map { .explore($0) }
        if !CinemaStore.isDirectMediaLink(trimmed) {
            list.append(.exploreShortcut(.movie, trimmed))
            list.append(.exploreShortcut(.tv, trimmed))
            list.append(.exploreShortcut(.anime, trimmed))
        }
        return list
    }

    var body: some View {
        ZStack(alignment: .top) {
            Color.black.opacity(0.56)
                .ignoresSafeArea()
                .onTapGesture { dismiss() }

            VStack(spacing: 0) {
                // 搜索输入行
                HStack(spacing: 12) {
                    Image(systemName: CinemaStore.isDirectMediaLink(trimmed) ? "link" : "magnifyingglass")
                        .font(.system(size: 16, weight: .medium))
                        .foregroundStyle(CinemaStore.isDirectMediaLink(trimmed) ? CinemaTheme.amberGlow : CinemaTheme.secondary)

                    TextField("搜影库、全网影视动画、本周追番，或粘贴磁力 / 115 链接…", text: $query)
                        .textFieldStyle(.plain)
                        .font(.system(size: 16, weight: .regular))
                        .foregroundStyle(CinemaTheme.primary)
                        .focused($fieldFocused)
                        .onSubmit {
                            activateSelected(playDirectly: false)
                        }

                    if loadingLibrary || loadingExplore {
                        ProgressView().controlSize(.small)
                    } else if !query.isEmpty {
                        Button {
                            query = ""
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .font(.system(size: 14))
                                .foregroundStyle(CinemaTheme.tertiary)
                        }
                        .buttonStyle(.plain)
                    }

                    Text("ESC")
                        .font(.system(size: 10, weight: .semibold, design: .monospaced))
                        .foregroundStyle(CinemaTheme.tertiary)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 3)
                        .background(Color.white.opacity(0.08), in: RoundedRectangle(cornerRadius: 5, style: .continuous))
                }
                .padding(.horizontal, 18)
                .frame(height: 56)

                Divider().overlay(CinemaTheme.hairline)

                // 结果列表
                ScrollViewReader { proxy in
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 2) {
                            let all = entries
                            if all.isEmpty {
                                VStack(spacing: 8) {
                                    Image(systemName: "sparkles.tv")
                                        .font(.system(size: 24, weight: .light))
                                        .foregroundStyle(CinemaTheme.tertiary)
                                    Text(trimmed.isEmpty ? "输入片名、演员或粘贴资源链接" : "没找到直接匹配项，按回车去全网探索")
                                        .font(.system(size: 13))
                                        .foregroundStyle(CinemaTheme.secondary)
                                }
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 42)
                            } else {
                                if trimmed.isEmpty {
                                    sectionHeader("继续观看")
                                }
                                ForEach(Array(all.enumerated()), id: \.element.id) { idx, entry in
                                    if shouldShowHeader(at: idx, in: all) {
                                        sectionHeader(headerTitle(for: entry))
                                    }
                                    entryRow(entry, isSelected: idx == selectedIndex)
                                        .id(entry.id)
                                        .onTapGesture {
                                            selectedIndex = idx
                                            activate(entry, playDirectly: false)
                                        }
                                }
                            }
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 8)
                    }
                    .frame(maxHeight: 460)
                    .onChange(of: selectedIndex) { _, idx in
                        let all = entries
                        if all.indices.contains(idx) {
                            withAnimation(.easeOut(duration: 0.12)) {
                                proxy.scrollTo(all[idx].id, anchor: .center)
                            }
                        }
                    }
                }

                Divider().overlay(CinemaTheme.hairline)

                // 底部轻量快捷键提示
                HStack(spacing: 16) {
                    keyHint("↑↓", "选择")
                    keyHint("↵", "打开")
                    keyHint("⇧↵", "秒播已入库")
                    Spacer()
                    Text("影库 · 追番 · 探索 · 直链一站直达")
                        .font(.system(size: 11))
                        .foregroundStyle(CinemaTheme.tertiary)
                }
                .padding(.horizontal, 16)
                .frame(height: 34)
            }
            .frame(width: 640)
            .background {
                ZStack {
                    Rectangle().fill(.ultraThinMaterial)
                    CinemaTheme.canvas.opacity(0.68)
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 18, style: .continuous)
                    .strokeBorder(Color.white.opacity(0.15), lineWidth: 0.8)
            )
            .shadow(color: .black.opacity(0.62), radius: 36, y: 18)
            .padding(.top, 84)
        }
        .onAppear {
            fieldFocused = true
            selectedIndex = 0
            installKeyMonitor()
        }
        .onDisappear {
            searchTask?.cancel()
            if let m = keyMonitor {
                NSEvent.removeMonitor(m)
                keyMonitor = nil
            }
        }
        .onChange(of: query) { _, _ in
            selectedIndex = 0
            scheduleUnifiedSearch()
        }
    }

    private func shouldShowHeader(at index: Int, in all: [PaletteEntry]) -> Bool {
        guard !trimmed.isEmpty else { return false }
        if index == 0 { return true }
        return headerTitle(for: all[index]) != headerTitle(for: all[index - 1])
    }

    private func headerTitle(for entry: PaletteEntry) -> String {
        switch entry {
        case .directLink: return "资源直链"
        case .library: return "影库已有"
        case .schedule: return "本周追番"
        case .explore: return "全网探索 · 可一键入库"
        case .exploreShortcut: return "按分类继续探索"
        }
    }

    private func sectionHeader(_ text: String) -> some View {
        Text(text)
            .font(.system(size: 11, weight: .semibold))
            .foregroundStyle(CinemaTheme.tertiary)
            .padding(.horizontal, 10)
            .padding(.top, 8)
            .padding(.bottom, 4)
    }

    private func keyHint(_ key: String, _ label: String) -> some View {
        HStack(spacing: 5) {
            Text(key)
                .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                .foregroundStyle(CinemaTheme.primary.opacity(0.86))
                .padding(.horizontal, 5)
                .padding(.vertical, 2)
                .background(Color.white.opacity(0.09), in: RoundedRectangle(cornerRadius: 4, style: .continuous))
            Text(label)
                .font(.system(size: 11))
                .foregroundStyle(CinemaTheme.tertiary)
        }
    }

    @ViewBuilder
    private func entryRow(_ entry: PaletteEntry, isSelected: Bool) -> some View {
        HStack(spacing: 12) {
            switch entry {
            case let .directLink(raw):
                Image(systemName: "link.badge.plus")
                    .font(.system(size: 16, weight: .semibold))
                    .foregroundStyle(CinemaTheme.amberGlow)
                    .frame(width: 34, height: 48)
                VStack(alignment: .leading, spacing: 3) {
                    Text("立即解析链接并入库")
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(CinemaTheme.primary)
                    Text(raw)
                        .font(.system(size: 11.5, design: .monospaced))
                        .foregroundStyle(CinemaTheme.secondary)
                        .lineLimit(1)
                }
                Spacer()
                badgePill("入库", accent: true)

            case let .library(card):
                RemoteImage(
                    candidates: [card.poster, card.still, card.backdrop],
                    targetPixelSize: CGSize(width: 72, height: 108),
                    fallbackSymbol: "film"
                )
                .equatable()
                .frame(width: 34, height: 48)
                .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))

                VStack(alignment: .leading, spacing: 3) {
                    Text(verbatim: card.displayTitle)
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(CinemaTheme.primary)
                        .lineLimit(1)
                    HStack(spacing: 6) {
                        if let k = card.kindLabel, !k.isEmpty {
                            Text(k)
                        }
                        if let y = card.year {
                            Text(String(y)).monospacedDigit()
                        }
                        if let s = card.displayScore {
                            Text(s).foregroundStyle(CinemaTheme.amberGlow)
                        }
                        if let rem = card.remainText {
                            Text(rem).foregroundStyle(CinemaTheme.amberGlow)
                        }
                    }
                    .font(.system(size: 11.5))
                    .foregroundStyle(CinemaTheme.secondary)
                    .lineLimit(1)
                }
                Spacer()
                Button {
                    dismiss()
                    store.playPrimary(card: card)
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "play.fill").font(.system(size: 10))
                        Text("秒播")
                    }
                    .font(.system(size: 11.5, weight: .semibold))
                    .foregroundStyle(.white)
                    .padding(.horizontal, 10)
                    .frame(height: 26)
                    .background(CinemaTheme.amber, in: Capsule())
                }
                .buttonStyle(CinemaTactileButtonStyle())

            case let .schedule(item):
                RemoteImage(
                    urlString: item.poster,
                    targetPixelSize: CGSize(width: 72, height: 108),
                    fallbackSymbol: "calendar"
                )
                .equatable()
                .frame(width: 34, height: 48)
                .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
                VStack(alignment: .leading, spacing: 3) {
                    Text(verbatim: item.name)
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(CinemaTheme.primary)
                        .lineLimit(1)
                    HStack(spacing: 6) {
                        if let wd = item.weekdayLabel, !wd.isEmpty { Text(wd) }
                        if let s = item.score, s > 0 { Text(String(format: "★ %.1f", s)) }
                        if !item.nameJp.isEmpty && item.nameJp != item.name { Text(item.nameJp) }
                    }
                    .font(.system(size: 11.5))
                    .foregroundStyle(CinemaTheme.secondary)
                    .lineLimit(1)
                }
                Spacer()
                badgePill(item.inLibrary ? "已在库" : (item.subscribed ? "已追番" : "追番表"), accent: item.inLibrary)

            case let .explore(item):
                RemoteImage(
                    urlString: item.poster,
                    targetPixelSize: CGSize(width: 72, height: 108),
                    fallbackSymbol: "safari"
                )
                .equatable()
                .frame(width: 34, height: 48)
                .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
                VStack(alignment: .leading, spacing: 3) {
                    Text(verbatim: item.title)
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(CinemaTheme.primary)
                        .lineLimit(1)
                    HStack(spacing: 6) {
                        Text(item.platform ?? item.kind.label)
                        if !item.year.isEmpty { Text(item.year).monospacedDigit() }
                        if let score = store.discovery.rated(item).scoreLabel {
                            Text(score).foregroundStyle(CinemaTheme.amberGlow)
                        }
                    }
                    .font(.system(size: 11.5))
                    .foregroundStyle(CinemaTheme.secondary)
                    .lineLimit(1)
                }
                Spacer()
                badgePill(item.embyId != nil ? "已在库" : "探索详情", accent: item.embyId != nil)

            case let .exploreShortcut(kind, q):
                Image(systemName: "safari")
                    .font(.system(size: 14))
                    .foregroundStyle(CinemaTheme.secondary)
                    .frame(width: 34, height: 32)
                Text("在全网「\(kind.label)」中搜索「\(q)」")
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(CinemaTheme.primary)
                Spacer()
                Image(systemName: "arrow.up.right")
                    .font(.system(size: 11))
                    .foregroundStyle(CinemaTheme.tertiary)
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
        .background(
            isSelected ? Color.white.opacity(0.11) : Color.clear,
            in: RoundedRectangle(cornerRadius: 10, style: .continuous)
        )
        .contentShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    private func badgePill(_ text: String, accent: Bool) -> some View {
        Text(text)
            .font(.system(size: 11, weight: .medium))
            .foregroundStyle(accent ? CinemaTheme.primary : CinemaTheme.secondary)
            .padding(.horizontal, 9)
            .padding(.vertical, 3)
            .background(
                accent ? Color.white.opacity(0.14) : Color.white.opacity(0.07),
                in: Capsule()
            )
    }

    private func scheduleUnifiedSearch() {
        searchTask?.cancel()
        let q = trimmed
        guard !q.isEmpty else {
            libraryHits = []
            exploreHits = []
            loadingLibrary = false
            loadingExplore = false
            return
        }
        guard !CinemaStore.isDirectMediaLink(q) else {
            libraryHits = []
            exploreHits = []
            loadingLibrary = false
            loadingExplore = false
            return
        }
        guard let client = store.client else { return }

        searchTask = Task {
            try? await Task.sleep(for: .milliseconds(160))
            guard !Task.isCancelled else { return }
            loadingLibrary = true
            loadingExplore = q.count >= 2

            async let libTask: [CinemaCard] = {
                var comps = URLComponents()
                comps.queryItems = [URLQueryItem(name: "q", value: q)]
                let qs = comps.percentEncodedQuery.map { "?\($0)" } ?? ""
                let resp = try? await client.get("api/cinema/search\(qs)", as: CinemaSearchResponse.self)
                return resp?.items ?? []
            }()

            async let expTask: [ExploreTitle] = {
                guard q.count >= 2 else { return [] }
                let mFilter = ExploreFilter(kind: .movie, query: q)
                let tFilter = ExploreFilter(kind: .tv, query: q)
                async let movies = try? client.get(mFilter.path(1, fresh: false), as: ExplorePage.self)
                async let shows = try? client.get(tFilter.path(1, fresh: false), as: ExplorePage.self)
                let m = (await movies)?.items.prefix(3) ?? []
                let t = (await shows)?.items.prefix(3) ?? []
                return Array(m) + Array(t)
            }()

            let libs = await libTask
            if !Task.isCancelled && trimmed == q {
                libraryHits = libs
                loadingLibrary = false
            }
            let exps = await expTask
            if !Task.isCancelled && trimmed == q {
                exploreHits = exps
                loadingExplore = false
            }
        }
    }

    private func installKeyMonitor() {
        guard keyMonitor == nil else { return }
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            guard store.showCommandPalette else { return event }
            if let tv = NSApp.keyWindow?.firstResponder as? NSTextView, tv.hasMarkedText() {
                return event
            }
            let total = entries.count
            switch event.keyCode {
            case 53: // Esc
                dismiss()
                return nil
            case 125: // Down
                if total > 0 { selectedIndex = (selectedIndex + 1) % total }
                return nil
            case 126: // Up
                if total > 0 { selectedIndex = (selectedIndex - 1 + total) % total }
                return nil
            case 36, 76: // Return
                let shift = event.modifierFlags.contains(.shift)
                activateSelected(playDirectly: shift)
                return nil
            default:
                return event
            }
        }
    }

    private func activateSelected(playDirectly: Bool) {
        let all = entries
        guard all.indices.contains(selectedIndex) else {
            if !trimmed.isEmpty {
                dismiss()
                store.openExplore(trimmed, kind: .movie)
            }
            return
        }
        activate(all[selectedIndex], playDirectly: playDirectly)
    }

    private func activate(_ entry: PaletteEntry, playDirectly: Bool) {
        dismiss()
        switch entry {
        case let .directLink(raw):
            store.selectSection(.ingest)
            store.ingestQuery = raw
            Task { await store.searchOrResolveMedia(raw) }
        case let .library(card):
            if playDirectly {
                store.playPrimary(card: card)
            } else {
                store.openDetail(itemID: card.detailTargetID)
            }
        case let .schedule(item):
            if item.inLibrary && !item.embyId.isEmpty {
                store.openDetail(itemID: item.embyId)
            } else {
                store.openAnime(item)
            }
        case let .explore(item):
            if let eid = item.embyId, !eid.isEmpty {
                store.openDetail(itemID: eid)
            } else {
                store.selectSection(.discover)
                store.discovery.open(item, client: store.client)
            }
        case let .exploreShortcut(kind, q):
            store.openExplore(q, kind: kind)
        }
    }

    private func dismiss() {
        withAnimation(.easeOut(duration: 0.14)) {
            store.showCommandPalette = false
        }
    }
}
