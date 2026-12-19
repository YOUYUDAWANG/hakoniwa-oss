import SwiftUI

@MainActor
extension HakoniwaModel {
    func openChatWork(_ item: SanctuaryCreation) {
        guard owner, !item.preview, !item.isDeskKit, !item.isSample, item.codeHtml?.isEmpty == false else { return }
        let key = "slug:" + item.slug
        let same = pendingScope?.object == key && (workingCreation == nil || workingCreation?.version == item.version)
        let value = same ? pendingScope?.kitSnapshot : nil
        if let old = workingCreation, old.id != item.id { visibleKitScopes[old.slug] = nil }
        workingCreation = item
        pendingScope = ChatScopeContext(area: "sanctuary", object: key, label: item.title, kitSnapshot: value)
    }

    func closeChatWork() {
        guard let current = workingCreation else { return }
        workingCreation = nil
        visibleKitScopes[current.slug] = nil
        if pendingScope?.object == "slug:" + current.slug { pendingScope = nil }
    }

    func savedChatWorks() async throws -> [SanctuaryCreation] {
        guard owner, let client else { throw LifeFailure.notConfigured }
        let epoch = authEpoch
        let items = try await client.get("api/sanctuary/creations?saved=1&limit=200", as: [SanctuaryCreation].self, owner: true)
        guard owner, epoch == authEpoch else { throw CancellationError() }
        return items.filter(\.heart)
    }

    func saveChatWork(_ item: SanctuaryCreation, heart: Bool, area: String) async throws {
        guard owner, let client, !item.preview else { throw LifeFailure.notConfigured }
        let epoch = authEpoch
        let reply = try await client.post("api/sanctuary/creations/\(item.id)/heart",
            json: ["heart": heart ? 1 : 0, "shelf_area": area], as: SanctuaryCreation.self, owner: true)
        guard owner, epoch == authEpoch, reply.id == item.id else { throw CancellationError() }
        if workingCreation?.id == item.id {
            workingCreation?.heart = reply.heart
            workingCreation?.shelfArea = reply.shelfArea
        }
        if let index = sanctuaryCreations.firstIndex(where: { $0.id == item.id }) {
            sanctuaryCreations[index].heart = reply.heart
            sanctuaryCreations[index].shelfArea = reply.shelfArea
        }
    }
}

enum WorkArea: String, CaseIterable {
    case economy, books, music, calendar
    var title: String {
        switch self {
        case .economy: "经济"
        case .books: "阅读"
        case .music: "听歌"
        case .calendar: "日历"
        }
    }
}

private struct PageWorkShelf: ViewModifier {
    @Environment(HakoniwaModel.self) private var life
    let area: WorkArea
    @State private var items: [SanctuaryCreation] = []
    @State private var selected: SanctuaryCreation?

    func body(content: Content) -> some View {
        content
            .toolbar {
                if life.owner && !items.isEmpty {
                    ToolbarItem(placement: .topBarTrailing) {
                        Menu {
                            ForEach(items) { item in Button(item.title) { selected = item } }
                        } label: {
                            Image(systemName: "bookmark")
                        }.accessibilityLabel("本页收藏的作品")
                    }
                }
            }
            .task(id: life.owner) {
                guard life.owner else { items = []; selected = nil; return }
                guard let saved = try? await life.savedChatWorks(), !Task.isCancelled else { return }
                items = saved.filter { $0.shelfArea == area.rawValue }
            }
            .sheet(item: $selected) { item in
                SanctuaryRunnerSheet(slug: item.slug).environment(life)
            }
    }
}

extension View {
    func workShelf(for area: WorkArea) -> some View { modifier(PageWorkShelf(area: area)) }
}

struct SavedChatWorks: View {
    @Environment(HakoniwaModel.self) private var life
    let onPicked: () -> Void
    @State private var expanded = false
    @State private var items: [SanctuaryCreation]?
    @State private var problem = false
    @State private var opening = false

    var body: some View {
        DisclosureGroup(isExpanded: $expanded) {
            if problem {
                Button("再试一次") { Task { await load() } }
            } else if let items {
                if items.isEmpty { Text("在「边聊边改」里收藏，之后可以从这里打开。").font(.footnote) }
                ForEach(items) { item in
                    Button {
                        Task { await pick(item) }
                    } label: {
                        HStack {
                            Text(item.title).lineLimit(1)
                            Spacer()
                            if let area = WorkArea(rawValue: item.shelfArea ?? "") {
                                Text(area.title).font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    }.disabled(opening)
                }
            } else { ProgressView() }
        } label: { Label("收藏的作品", systemImage: "bookmark") }
        .task(id: expanded) { if expanded { await load() } }
    }

    private func load() async {
        problem = false
        do { items = try await life.savedChatWorks() }
        catch { if !Task.isCancelled { problem = true } }
    }

    private func pick(_ item: SanctuaryCreation) async {
        let thread = life.currentThread?.id
        let epoch = life.authEpoch
        opening = true
        defer { opening = false }
        if item.isDeskKit || item.isSample {
            onPicked()
            life.activeSanctuarySlug = item.slug
            return
        }
        do {
            let current = try await life.fetchSanctuaryDetail(slug: item.slug)
            guard expanded, thread == life.currentThread?.id, epoch == life.authEpoch, current.id == item.id else { return }
            life.openChatWork(current)
            onPicked()
        } catch { problem = true }
    }
}

struct ChatWorkPane: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    let item: SanctuaryCreation
    @Binding var expanded: Bool
    @State private var previous: SanctuaryCreation?
    @State private var busy = false
    @State private var notice = ""

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 0) {
                Text(item.title).hkFont(15, .semibold).lineLimit(1)
                Spacer(minLength: 4)
                if item.version > 1 {
                    Button(previous == nil ? "上一版" : "回到新版") { togglePreview() }
                        .hkFont(13, .medium).frame(minWidth: 44, minHeight: 44).disabled(busy)
                }
                Button { expanded.toggle() } label: {
                    Image(systemName: expanded ? "chevron.up" : "chevron.down").frame(width: 44, height: 44)
                }.accessibilityLabel(expanded ? "恢复分屏" : "放大作品")
                Menu {
                    Button(item.heart ? "取消收藏" : "收藏作品") { save(!item.heart, "") }
                    Section("放到页面") {
                        ForEach(WorkArea.allCases, id: \.self) { area in
                            Button { save(true, area.rawValue) } label: {
                                if item.shelfArea == area.rawValue { Label(area.title, systemImage: "checkmark") }
                                else { Text(area.title) }
                            }
                        }
                        if item.shelfArea != nil { Button("只在收藏中保留") { save(true, "") } }
                    }
                } label: {
                    Image(systemName: item.heart ? "bookmark.fill" : "bookmark").frame(width: 44, height: 44)
                }
                .accessibilityLabel("收藏和放置作品").disabled(busy || previous != nil)
                Button { life.closeChatWork() } label: {
                    Image(systemName: "xmark").frame(width: 44, height: 44)
                }.accessibilityLabel("回到正文")
            }
            .foregroundStyle(palette.inkPrimary)
            if !notice.isEmpty || previous != nil {
                Text(previous != nil ? "上一版 · 试用不会保存" : notice)
                    .hkFont(12).foregroundStyle(palette.inkSecondary).lineLimit(1)
            }
            ScrollView {
                let visible = previous ?? item
                SanctuaryCodeView(detail: visible, inline: true)
                    .id(visible.version)
            }
        }
        .padding(.leading, 18).padding(.trailing, 10)
        .task(id: life.isCurrentThreadRunning ? nil : life.messages.last?.id) {
            guard !life.isCurrentThreadRunning, life.messages.last?.pageSlugs.contains(where: { $0.slug == item.slug }) == true else { return }
            do {
                let next = try await life.fetchSanctuaryDetail(slug: item.slug, markSeen: false)
                guard !Task.isCancelled, life.workingCreation?.id == next.id, next.id == item.id, next.version > item.version else { return }
                previous = nil
                life.openChatWork(next)
                notice = "已更新到第 \(next.version) 版"
            } catch { if !Task.isCancelled { notice = "暂时读不到新版，保留当前内容" } }
        }
    }

    private func togglePreview() {
        if previous != nil { previous = nil; notice = ""; return }
        busy = true
        Task {
            defer { busy = false }
            do {
                let old = try await life.fetchSanctuaryDetail(slug: item.slug, markSeen: false, previous: true)
                guard old.id == item.id, old.version < item.version, life.workingCreation?.version == item.version else { return }
                previous = old
            } catch { notice = "暂时打不开上一版" }
        }
    }

    private func save(_ heart: Bool, _ area: String) {
        busy = true
        Task {
            defer { busy = false }
            do {
                try await life.saveChatWork(item, heart: heart, area: area)
                notice = !heart ? "已取消收藏" : WorkArea(rawValue: area).map { "已放到\($0.title)页" } ?? "已收藏"
            } catch { notice = "没存上，请重试" }
        }
    }
}
