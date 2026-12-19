import SwiftUI

/// 左侧抽屉：空间直达 + 对话（主对话和话题）+ 底部 `[ ⚙️ ] [ 搜索 ] [ ✏️ ]`。四个页签只在底栏，不在这里重复。
struct MuseDrawerView: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    var onSelectSpace: (MuseSpaceKind) -> Void
    var onClose: () -> Void
    var onOpenSettings: () -> Void
    var onOpenSearch: () -> Void
    var onOpenProfile: (() -> Void)? = nil

    private static let quickSpaces: [(MuseSpaceKind, String, Color)] = [
        (.atelier, "paintbrush.pointed.fill", Color(red: 0.78, green: 0.42, blue: 0.24)),
        (.economy, "yensign.circle.fill", Color(red: 0.82, green: 0.52, blue: 0.14)),
        (.review, "map.fill", Color(red: 0.16, green: 0.65, blue: 0.45)),
        (.projects, "square.stack.3d.up.fill", Color(red: 0.48, green: 0.40, blue: 0.82)),
        (.sanctuary, "sparkles", Color(red: 0.84, green: 0.36, blue: 0.42)),
    ]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .center) {
                Text("箱庭")
                    .hkFont(22, .bold)
                    .kerning(-0.4)
                    .foregroundStyle(palette.inkPrimary)
                Spacer()
                if let onOpenProfile {
                    Button {
                        HibiHaptics.light()
                        onOpenProfile()
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "sparkles")
                                .font(.system(size: 11.5, weight: .semibold))
                            Text("虹夏状态")
                                .hkFont(12.5, .medium)
                        }
                        .foregroundStyle(palette.inkSecondary)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background(palette.surface, in: Capsule())
                        .overlay(Capsule().strokeBorder(palette.divider, lineWidth: 0.75))
                    }
                    .buttonStyle(HakoniwaPressStyle())
                    .accessibilityLabel("打开虹夏中控页")
                }
            }
            .padding(.horizontal, 20)
            .padding(.top, 14)
            .padding(.bottom, 12)

            ScrollView(showsIndicators: false) {
                VStack(alignment: .leading, spacing: 20) {
                    // 1. 空间快捷直达
                    VStack(alignment: .leading, spacing: 4) {
                        Text("空间")
                            .hkFont(12.5, .medium)
                            .foregroundStyle(palette.inkMuted)
                            .padding(.horizontal, 12)
                            .padding(.bottom, 2)

                        ForEach(Self.quickSpaces, id: \.0) { kind, icon, tint in
                            Button {
                                HibiHaptics.selection()
                                onSelectSpace(kind)
                            } label: {
                                HStack(spacing: 12) {
                                    Image(systemName: icon)
                                        .font(.system(size: 15, weight: .semibold))
                                        .foregroundStyle(tint)
                                        .frame(width: 26)
                                    Text(kind.title)
                                        .hkFont(15.5, .medium)
                                        .foregroundStyle(palette.inkPrimary)
                                    Spacer()
                                }
                                .padding(.horizontal, 12)
                                .frame(height: 42)
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                    }

                    SpaceThinRule().padding(.horizontal, 12)

                    // 2. 对话：主对话固定在最上面，下面是话题
                    VStack(alignment: .leading, spacing: 6) {
                        Text("对话")
                            .hkFont(12.5, .medium)
                            .foregroundStyle(palette.inkMuted)
                            .padding(.horizontal, 12)

                        Button {
                            HibiHaptics.selection()
                            life.selectedTab = .chat
                            onClose()
                            Task { await life.openMainThread() }
                        } label: {
                            HStack(spacing: 8) {
                                Text("虹夏")
                                    .hkFont(14.5, life.isInMainThread ? .semibold : .regular)
                                    .foregroundStyle(palette.inkPrimary)
                                Spacer()
                            }
                            .padding(.horizontal, 12)
                            .frame(height: 38)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)

                        if life.sideThreads.isEmpty {
                            Text("你发起的话题会显示在这里")
                                .hkFont(13.5)
                                .foregroundStyle(palette.inkMuted)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 4)
                        } else {
                            ForEach(life.sideThreads.prefix(12)) { thread in
                                Button {
                                    HibiHaptics.selection()
                                    life.selectedTab = .chat
                                    onClose()
                                    Task { await life.openThread(thread.id) }
                                } label: {
                                    HStack(spacing: 8) {
                                        if thread.unread {
                                            Circle().fill(palette.inkPrimary).frame(width: 6, height: 6)
                                        }
                                        Text(thread.displayTitle)
                                            .hkFont(14.5, life.currentThread?.id == thread.id ? .semibold : .regular)
                                            .foregroundStyle(palette.inkPrimary)
                                            .lineLimit(1)
                                        Spacer()
                                    }
                                    .padding(.horizontal, 12)
                                    .frame(height: 38)
                                    .contentShape(Rectangle())
                                }
                                .buttonStyle(.plain)
                                .contextMenu {
                                    Button("归档", role: .destructive) {
                                        Task { await life.archiveThread(thread.id) }
                                    }
                                }
                            }
                        }
                    }
                }
                .padding(.horizontal, 8)
                .padding(.bottom, 16)
            }
            .hkScrollEdgeSoft(.vertical)
            .hkBottomSafeAreaBar {
                // 4. 底部 Muse 同款液态玻璃三件套 [ ⚙️ ] [ 搜索 ] [ ✏️ ]
                HStack(spacing: 10) {
                    MuseCircleGlassButton(size: 44, accessibility: "设置", action: onOpenSettings) {
                        Image(systemName: "gearshape")
                            .font(.system(size: 18, weight: .regular))
                    }

                    Button {
                        HibiHaptics.light()
                        onOpenSearch()
                    } label: {
                        HStack(spacing: 6) {
                            Text("搜索")
                                .hkFont(15)
                                .foregroundStyle(palette.inkMuted)
                            Spacer()
                        }
                        .padding(.horizontal, 16)
                        .frame(height: 44)
                        .spaceFloatingCapsule(prominence: 0.65, interactive: true)
                    }
                    .buttonStyle(.plain)

                    MuseCircleGlassButton(size: 44, accessibility: "新开话题") {
                        life.selectedTab = .chat
                        onClose()
                        Task { await life.startNewThread() }
                    } label: {
                        Image(systemName: "square.and.pencil")
                            .font(.system(size: 17, weight: .regular))
                    }
                }
                .padding(.horizontal, 16)
                .padding(.top, 6)
                .padding(.bottom, 12)
            }
        }
        .background(palette.canvas.ignoresSafeArea())
    }
}
