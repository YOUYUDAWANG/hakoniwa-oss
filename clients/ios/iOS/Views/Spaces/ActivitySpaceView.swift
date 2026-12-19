import SwiftUI

/// 待定与推进全览（作为「更多」二级页推入，去掉手动刷新与后台运维口吻）。
struct ActivitySpaceView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette

    var body: some View {
        ActivityBodyContent(embeddedInSheet: false)
            .hkScrollEdgeSoft(.top)
            .background { MusePageBackdrop() }
            .navigationTitle("待定与推进")
            .navigationBarTitleDisplayMode(.large)
            .task {
                await life.loadSpace(.activity)
            }
    }
}

enum DecisionEntry: Identifiable {
    case promise(DecidePromiseItem)
    case butler(DecideButlerItem)
    case ask(LoopAskCard)
    case draft(OutboxDraft)
    case mailTodo(DecideMailTodoItem)
    case portrait(DecidePortraitItem)
    case handoff(DevHandoff)

    var id: String {
        switch self {
        case let .promise(p): "promise:\(p.id)"
        case let .butler(b): "butler:\(b.id)"
        case let .ask(a): "ask:\(a.id)"
        case let .draft(d): "draft:\(d.id)"
        case let .mailTodo(m): "mail:\(m.id)"
        case let .portrait(u): "portrait:\(u.id)"
        case let .handoff(h): "handoff:\(h.deliverableId)"
        }
    }

    var deferInfo: (id: String, kind: String, title: String)? {
        switch self {
        case let .promise(p):
            let t = p.person.isEmpty ? p.what : "答应 \(p.person)：\(p.what)"
            return ("promise:\(p.id)", "promise", t)
        case let .butler(b):
            return ("butler:\(b.id)", "butler", b.title)
        case let .ask(a):
            return ("ask:\(a.id)", "ask", a.title)
        case let .draft(d):
            return ("draft:\(d.id)", "draft", d.subject ?? "待发信件")
        case let .mailTodo(m):
            return ("mail:\(m.id)", "mail", m.action)
        case .portrait:
            return nil
        case let .handoff(h):
            let t = (h.taskTitle?.isEmpty == false ? h.taskTitle : nil) ?? h.title
            return (h.deskCardID, "handoff", t)
        }
    }

    @MainActor
    static func collect(from life: HakoniwaModel) -> [DecisionEntry] {
        var list: [DecisionEntry] = []
        list.append(contentsOf: life.actionablePromises.map(DecisionEntry.promise))
        list.append(contentsOf: life.actionableButlerItems.map(DecisionEntry.butler))
        list.append(contentsOf: life.actionableAskCards.map(DecisionEntry.ask))
        list.append(contentsOf: life.actionableDrafts.map(DecisionEntry.draft))
        list.append(contentsOf: life.actionableMailTodos.map(DecisionEntry.mailTodo))
        list.append(contentsOf: life.actionablePortraits.map(DecisionEntry.portrait))
        if life.owner {
            list.append(contentsOf: life.visibleHandoffs.map(DecisionEntry.handoff))
        }
        return list
    }
}

struct DecisionEntryView: View {
    let entry: DecisionEntry
    var isLead: Bool
    var onCompleted: (() -> Void)? = nil

    var body: some View {
        switch entry {
        case let .promise(p):
            PromiseDecideRow(item: p, highlightPrimary: isLead, onCompleted: onCompleted)
        case let .butler(item):
            ButlerDecideRow(item: item, highlightPrimary: isLead, onCompleted: onCompleted)
        case let .ask(card):
            LoopAskRow(card: card, highlightPrimary: isLead, onCompleted: onCompleted)
        case let .draft(draft):
            OutboxDraftRow(draft: draft, highlightPrimary: isLead, onCompleted: onCompleted)
        case let .mailTodo(m):
            MailTodoRow(item: m, highlightPrimary: isLead, onCompleted: onCompleted)
        case let .portrait(u):
            PortraitDecideRow(item: u, highlightPrimary: isLead, onCompleted: onCompleted)
        case let .handoff(h):
            DevHandoffRow(handoff: h, highlightPrimary: isLead, onCompleted: onCompleted)
        }
    }
}

struct ActivityBodyContent: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    var embeddedInSheet: Bool

    private var entries: [DecisionEntry] {
        DecisionEntry.collect(from: life)
    }

    var body: some View {
        ScrollView(showsIndicators: false) {
            VStack(alignment: .leading, spacing: 24) {
                if !life.owner {
                    SpaceContentCard {
                        VStack(alignment: .leading, spacing: 12) {
                            Text("解锁后即可查看并处理待办与来信。")
                                .hkFont(15)
                                .foregroundStyle(palette.inkSecondary)
                            SpaceActionPill(label: "解锁箱庭", style: .primary) {
                                Task { await life.loginWithPasskey() }
                            }
                        }
                    }
                } else {
                    if let err = life.error {
                        SpaceStatusBanner(message: err) {
                            Task { await life.loadSpace(.activity, force: true) }
                        }
                    }

                    // 1. 等你定夺
                    VStack(alignment: .leading, spacing: 14) {
                        SpaceSectionTitle(title: "等你定", count: entries.count)
                        if entries.isEmpty {
                            Text("手头没有等你拍板的事。")
                                .hkFont(14.5)
                                .foregroundStyle(palette.inkMuted)
                        } else {
                            ForEach(Array(entries.enumerated()), id: \.element.id) { idx, entry in
                                SpaceContentCard {
                                    DecisionEntryView(entry: entry, isLead: idx == 0)
                                }
                            }
                        }
                    }

                    // 2. 正在推进
                    if !life.runningTasks.isEmpty {
                        VStack(alignment: .leading, spacing: 12) {
                            SpaceSectionTitle(title: "正在推进", count: life.runningTasks.count)
                            ForEach(life.runningTasks) { task in
                                Button {
                                    if let tid = task.t3ThreadId, !tid.isEmpty {
                                        life.openT3Thread(T3ThreadJumpTarget(threadId: tid, environmentId: task.t3EnvId ?? "", title: task.title))
                                    } else if let did = task.deliverableId, did > 0 {
                                        life.activeDeliverableID = did
                                    }
                                } label: {
                                    SpaceContentCard(padding: 14, cornerRadius: 16) {
                                        VStack(alignment: .leading, spacing: 6) {
                                            HStack {
                                                Text(task.title)
                                                    .hkFont(15, .semibold)
                                                    .foregroundStyle(palette.inkPrimary)
                                                Spacer()
                                                Text(task.statusLabel)
                                                    .hkFont(12, .medium)
                                                    .foregroundStyle(palette.mint)
                                            }
                                            if !task.stepLabel.isEmpty {
                                                Text(task.stepLabel)
                                                    .hkFont(13)
                                                    .foregroundStyle(palette.inkMuted)
                                            }
                                            if let pct = task.progressPct {
                                                GeometryReader { g in
                                                    ZStack(alignment: .leading) {
                                                        Capsule().fill(palette.divider).frame(height: 3)
                                                        Capsule().fill(palette.mint)
                                                            .frame(width: max(6, g.size.width * CGFloat(pct) / 100.0), height: 3)
                                                    }
                                                }
                                                .frame(height: 3)
                                            }
                                        }
                                    }
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }

                    // 3. 记着跟进
                    let remembers = life.herSide?.remembers ?? []
                    if !remembers.isEmpty || life.herSide?.her != nil {
                        VStack(alignment: .leading, spacing: 12) {
                            SpaceSectionTitle(title: "记着跟进", count: remembers.count)
                            if let status = life.herSide?.her {
                                HStack(spacing: 8) {
                                    Circle()
                                        .fill(status.online ? (status.busy ? palette.accent : palette.mint) : palette.inkMuted.opacity(0.4))
                                        .frame(width: 7, height: 7)
                                    Text(status.online ? (status.busy ? "虹夏正在处理手头的事…" : "虹夏在线") : (status.line.isEmpty ? "虹夏暂时离线" : status.line))
                                        .hkFont(13.5, .medium)
                                        .foregroundStyle(palette.inkSecondary)
                                }
                            }
                            if remembers.isEmpty {
                                Text("暂时没有挂着的事。")
                                    .hkFont(14)
                                    .foregroundStyle(palette.inkMuted)
                            } else {
                                SpaceContentCard(padding: 14, cornerRadius: 18) {
                                    VStack(alignment: .leading, spacing: 14) {
                                        ForEach(Array(remembers.enumerated()), id: \.element.id) { idx, rem in
                                            if idx > 0 { SpaceThinRule() }
                                            HStack(alignment: .top, spacing: 10) {
                                                Circle()
                                                    .fill(palette.accent.opacity(0.7))
                                                    .frame(width: 7, height: 7)
                                                    .padding(.top, 6)
                                                VStack(alignment: .leading, spacing: 3) {
                                                    Text(rem.title)
                                                        .hkFont(15, .medium)
                                                        .foregroundStyle(palette.inkPrimary)
                                                    let meta = [
                                                        rem.waitingFor.isEmpty ? nil : "在等：\(rem.waitingFor)",
                                                        rem.nextLook.flatMap { $0.isEmpty ? nil : "提醒 \($0)" },
                                                    ].compactMap { $0 }.joined(separator: " · ")
                                                    if !meta.isEmpty {
                                                        Text(meta)
                                                            .hkFont(12.5, .regular, mono: true)
                                                            .foregroundStyle(palette.inkMuted)
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }

                    // 4. 最近作品
                    if let made = life.herSide?.made, !made.isEmpty {
                        VStack(alignment: .leading, spacing: 10) {
                            SpaceSectionTitle(title: "最近做的东西", count: made.count)
                            SpaceContentCard(padding: 14, cornerRadius: 18) {
                                VStack(spacing: 12) {
                                    ForEach(Array(made.prefix(6).enumerated()), id: \.element.id) { idx, item in
                                        if idx > 0 { SpaceThinRule() }
                                        Button {
                                            if let slug = item.slug, !slug.isEmpty {
                                                life.activeSanctuarySlug = slug
                                            }
                                        } label: {
                                            HStack(spacing: 10) {
                                                Image(systemName: item.kind == "page" ? "sparkles.rectangle.stack" : "doc")
                                                    .hkFont(14)
                                                    .foregroundStyle(palette.inkSecondary)
                                                Text(item.name)
                                                    .hkFont(14.5, .medium)
                                                    .foregroundStyle(palette.inkPrimary)
                                                    .lineLimit(1)
                                                Spacer()
                                                if item.slug != nil {
                                                    Image(systemName: "chevron.right")
                                                        .hkFont(11, .semibold)
                                                        .foregroundStyle(palette.inkMuted)
                                                }
                                            }
                                        }
                                        .buttonStyle(.plain)
                                        .disabled(item.slug == nil)
                                    }
                                }
                            }
                        }
                    }
                }
            }
            .padding(.horizontal, 18)
            .padding(.top, embeddedInSheet ? 16 : 8)
            .padding(.bottom, 32)
        }
        .background(embeddedInSheet ? palette.canvas.ignoresSafeArea() : Color.clear.ignoresSafeArea())
        .refreshable {
            await life.loadSpace(.activity, force: true)
        }
    }
}
