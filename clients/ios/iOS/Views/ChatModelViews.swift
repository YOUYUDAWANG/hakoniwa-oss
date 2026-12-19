import SwiftUI

/// 聊天模型列表：对话页顶栏名牌里的「换模型」和设置里的「模型」打开的是同一张表。
struct ChatModelList: View {
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss

    @State private var query = ""

    private var filteredModels: [String] {
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let base = life.availableModels
        guard !q.isEmpty else { return base }
        return base.filter { m in
            m.lowercased().contains(q) || life.displayName(forModel: m).lowercased().contains(q)
        }
    }

    var body: some View {
        List {
            if life.loadingChatModels && life.availableModels.isEmpty {
                HStack(spacing: 10) {
                    ProgressView().tint(palette.inkMuted)
                    Text("正在拉取可用模型…")
                        .hkFont(14.5)
                        .foregroundStyle(palette.inkMuted)
                }
                .padding(.vertical, 6)
            } else if filteredModels.isEmpty {
                VStack(alignment: .leading, spacing: 8) {
                    Text(life.chatModelsError ?? (query.isEmpty ? "暂时没有取到模型列表。" : "没有匹配的模型。"))
                        .hkFont(14)
                        .foregroundStyle(life.chatModelsError == nil ? palette.inkMuted : palette.coral)
                    if query.isEmpty {
                        SpaceActionPill(label: "重新拉取", style: .secondary) {
                            Task { await life.loadChatModels(force: true) }
                        }
                    }
                }
                .padding(.vertical, 4)
            } else {
                ForEach(filteredModels, id: \.self) { modelID in
                    row(modelID)
                }
            }
        }
        .listStyle(.insetGrouped)
        .scrollContentBackground(.hidden)
        .scrollDismissesKeyboard(.interactively)
        .searchable(text: $query, placement: .navigationBarDrawer(displayMode: .always), prompt: "搜模型名称")
        .textInputAutocapitalization(.never)
        .autocorrectionDisabled()
        .refreshable { await life.loadChatModels(force: true) }
        .background(palette.canvas.ignoresSafeArea())
        .navigationTitle("模型")
        .navigationBarTitleDisplayMode(.inline)
        .task {
            if life.availableModels.isEmpty {
                await life.loadChatModels()
            }
        }
    }

    private func row(_ modelID: String) -> some View {
        let isSelected = (life.selectedModel == modelID) || (life.selectedModel.isEmpty && modelID == life.defaultModel)
        let isDefault = (modelID == life.defaultModel && !modelID.isEmpty)
        return Button {
            HibiHaptics.selection()
            life.selectedModel = modelID
            dismiss()
        } label: {
            HStack(spacing: 12) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(life.displayName(forModel: modelID))
                        .hkFont(15.5, isSelected ? .semibold : .regular)
                        .foregroundStyle(palette.inkPrimary)
                        .lineLimit(1)
                    if isDefault, let fb = life.defaultModelMeta?.fallbacks, !fb.isEmpty {
                        Text("备用：\(fb.prefix(2).joined(separator: " / "))")
                            .hkFont(12)
                            .foregroundStyle(palette.inkMuted)
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: 8)
                if isSelected {
                    Image(systemName: "checkmark")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(palette.inkPrimary)
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(isSelected ? .isSelected : [])
    }
}

/// 从对话页打开的半屏版本。
struct ChatModelPickerSheet: View {
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            ChatModelList()
                .toolbar {
                    ToolbarItem(placement: .topBarTrailing) {
                        Button {
                            dismiss()
                        } label: {
                            Image(systemName: "xmark")
                                .font(.system(size: 14, weight: .semibold))
                        }
                        .accessibilityLabel("关闭")
                    }
                }
        }
        .preferredColorScheme(palette.preferredColorScheme)
    }
}

/// 照 ChatGPT 手机版：点对话页顶部的名字出菜单，常用的思考挡位直接点，模型进列表换。
struct ChatModelTitleMenu<Label: View>: View {
    @Environment(HakoniwaModel.self) private var life
    var onPickModel: () -> Void
    @ViewBuilder var label: () -> Label

    var body: some View {
        @Bindable var life = life
        Menu {
            Picker("思考挡位", selection: $life.chatEffort) {
                ForEach(ChatEffortLevel.allCases) { level in
                    Text(level.title).tag(level)
                }
            }
            .pickerStyle(.inline)

            Button {
                onPickModel()
            } label: {
                Text("换模型")
                Text(life.activeModelName)
                Image(systemName: "cpu")
            }
        } label: {
            // 名牌本身很小，上下多让出一圈好点中。
            label()
                .padding(.horizontal, 6)
                .padding(.top, 4)
                .padding(.bottom, 6)
                .contentShape(Rectangle())
        }
        .padding(.bottom, -6)
        .menuOrder(.fixed)
        .accessibilityLabel("选择模型，现在是\(life.activeModelName)，思考\(life.chatEffort.title)")
    }
}
