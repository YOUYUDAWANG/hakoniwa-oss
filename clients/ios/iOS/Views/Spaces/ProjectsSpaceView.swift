import SwiftUI

/// 项目与工坊（集合 T3 三机实时工坊会话与项目进展/派活验收，顶部液态玻璃分段切换）。
struct ProjectsSpaceView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    @State private var selectedProject: ProjectMomentumItem?

    var body: some View {
        @Bindable var life = life
        Group {
            if !life.owner {
                VStack(spacing: 12) {
                    Spacer()
                    Text("解锁后查看 T3 工坊会话、项目进展与待验收成果。").hkFont(15).foregroundStyle(palette.inkMuted)
                    SpaceActionPill(label: "解锁箱庭", style: .primary) {
                        Task { await life.loginWithPasskey() }
                    }
                    Spacer()
                }
            } else {
                ScrollView(showsIndicators: false) {
                    VStack(alignment: .leading, spacing: 20) {
                        Button {
                            HibiHaptics.selection()
                            life.morePath = []
                            life.selectedTab = .workshop
                        } label: {
                            HStack(spacing: 10) {
                                Image(systemName: "terminal")
                                    .font(.system(size: 14, weight: .semibold))
                                    .foregroundStyle(palette.accentText)
                                Text(life.t3ActiveThreads.isEmpty
                                     ? "前往底栏「工坊」管理三机 T3 会话"
                                     : "工坊有 \(life.t3ActiveThreads.count) 条活跃会话")
                                    .hkFont(14, .semibold)
                                    .foregroundStyle(palette.inkPrimary)
                                Spacer()
                                Image(systemName: "chevron.right")
                                    .font(.system(size: 11, weight: .semibold))
                                    .foregroundStyle(palette.inkMuted)
                            }
                            .padding(.horizontal, 15)
                            .padding(.vertical, 12)
                            .background(palette.surface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                            .overlay(
                                RoundedRectangle(cornerRadius: 16, style: .continuous)
                                    .strokeBorder(palette.divider, lineWidth: 0.75)
                            )
                        }
                        .buttonStyle(HakoniwaPressStyle())

                        projectsAndHandoffsBody
                    }
                    .padding(.horizontal, 18)
                    .padding(.top, 8)
                    .padding(.bottom, 30)
                }
                .scrollDismissesKeyboard(.interactively)
                .hkKeyboardDismissToolbar()
                .hkScrollEdgeSoft(.top)
                .refreshable {
                    await life.loadSpace(.projects, force: true)
                }
            }
        }
        .background { MusePageBackdrop() }
        .navigationTitle("项目与工坊")
        .navigationBarTitleDisplayMode(.large)
        .task {
            await life.loadSpace(.projects)
        }
        .sheet(item: $selectedProject) { proj in
            CellarDrilldownSheet(kind: "project", ident: proj.slug, fallbackTitle: proj.name)
                .environment(life)
                .environment(\.hkPalette, palette)
        }
    }

    @ViewBuilder
    private var projectsAndHandoffsBody: some View {
        VStack(alignment: .leading, spacing: 22) {
            if let err = life.spaceErrors[.projects] {
                SpaceStatusBanner(message: err) {
                    Task { await life.loadSpace(.projects, force: true) }
                }
            }

            // 1. 等你验收的工坊成果
            if !life.visibleHandoffs.isEmpty {
                VStack(alignment: .leading, spacing: 14) {
                    SpaceSectionTitle(title: "等你验收", count: life.visibleHandoffs.count, trailing: "点开看改动")
                    ForEach(Array(life.visibleHandoffs.enumerated()), id: \.element.id) { idx, handoff in
                        SpaceContentCard {
                            DevHandoffRow(handoff: handoff, highlightPrimary: idx == 0, showKicker: false)
                        }
                    }
                }
            }

            // 2. 推进中的项目
            VStack(alignment: .leading, spacing: 14) {
                let projects = life.observatory?.projects ?? []
                SpaceSectionTitle(title: "项目进展", count: projects.count, trailing: "点按看详情")

                if life.spaceLoading.contains(.projects) && life.observatory == nil {
                    ProgressView().tint(palette.inkMuted).frame(maxWidth: .infinity, minHeight: 140)
                } else if projects.isEmpty {
                    Text("暂时没有可展示的项目状态。")
                        .hkFont(14.5)
                        .foregroundStyle(palette.inkMuted)
                } else {
                    SpaceContentCard(padding: 14) {
                        VStack(alignment: .leading, spacing: 14) {
                            ForEach(Array(projects.enumerated()), id: \.element.id) { idx, proj in
                                if idx > 0 { SpaceThinRule() }
                                projectRow(proj)
                            }
                        }
                    }
                }
            }

            // 3. 在线设备
            if let nodes = life.observatory?.fleet?.nodes, !nodes.isEmpty {
                VStack(alignment: .leading, spacing: 10) {
                    let onlineCnt = nodes.filter(\.online).count
                    SpaceSectionTitle(title: "在线设备", count: onlineCnt, trailing: "共 \(nodes.count) 台")
                    WrappingFlowRow(spacing: 8) {
                        ForEach(nodes) { node in
                            HStack(spacing: 6) {
                                Circle()
                                    .fill(node.online ? palette.mint : palette.inkMuted.opacity(0.4))
                                    .frame(width: 7, height: 7)
                                Text(node.name)
                                    .hkFont(13, .medium)
                                    .foregroundStyle(palette.inkPrimary)
                            }
                            .padding(.horizontal, 11)
                            .padding(.vertical, 6)
                            .background(palette.surface, in: Capsule())
                        }
                    }
                }
            }
        }
    }

    private func projectRow(_ proj: ProjectMomentumItem) -> some View {
        Button {
            selectedProject = proj
        } label: {
            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text(proj.name)
                        .hkFont(16.5, .semibold)
                        .foregroundStyle(palette.inkPrimary)
                    Spacer()
                    Text(proj.statusLabel)
                        .hkFont(12.5, .semibold)
                        .foregroundStyle(proj.awaitingCount > 0 ? palette.accentText : palette.inkMuted)
                }

                if !proj.milestone.isEmpty {
                    Text(proj.milestone)
                        .hkFont(14)
                        .lineSpacing(2)
                        .foregroundStyle(palette.inkSecondary)
                        .multilineTextAlignment(.leading)
                }

                HStack(alignment: .center, spacing: 10) {
                    // 7 日活跃迷你柱状条
                    if !proj.series.isEmpty {
                        let maxV = max(1, proj.series.map(\.count).max() ?? 1)
                        HStack(alignment: .bottom, spacing: 2.5) {
                            ForEach(proj.series.suffix(7)) { pt in
                                let h = pt.count > 0 ? max(4.0, 14.0 * Double(pt.count) / Double(maxV)) : 2.5
                                RoundedRectangle(cornerRadius: 1.5)
                                    .fill(pt.count > 0 ? palette.mint : palette.divider)
                                    .frame(width: 4, height: h)
                            }
                        }
                        .frame(height: 14, alignment: .bottom)
                    }

                    let facts = [
                        proj.activityLabel.isEmpty ? nil : proj.activityLabel,
                        proj.activeDays > 0 ? "7日活跃 \(proj.activeDays) 天" : nil,
                        proj.deliverables7d > 0 ? "\(proj.deliverables7d) 次交付" : nil,
                    ].compactMap { $0 }
                    if !facts.isEmpty {
                        Text(facts.joined(separator: " · "))
                            .hkFont(12, .regular, mono: true)
                            .foregroundStyle(palette.inkMuted)
                            .lineLimit(1)
                    }
                    Spacer()
                    Image(systemName: "chevron.right")
                        .hkFont(11, .semibold)
                        .foregroundStyle(palette.inkMuted)
                }
            }
            .contentShape(Rectangle())
            .spaceTextHalo()
        }
        .buttonStyle(.plain)
    }
}
