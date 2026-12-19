import SwiftUI

/// 曲绘自由画面参数与云端预设管理面板（服装 / 袜子 / 鞋子与赤足 / 头身比 / 全身景别 / 视角 / 聚焦重点）。
/// 与 Web 端共享云端预设库，支持一键套用内置预设、自由微调并保存/删除自己的自定义预设。
struct SongArtPresetSheet: View {
    @Bindable var store: YinqiStore
    @Environment(\.dismiss) private var dismiss
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    @State private var activePresetID: String = "preset_auto"
    @State private var draftParams: SongArtVisualPresetParams = .allAuto
    @State private var newPresetName: String = ""
    @State private var isBusy = false
    @State private var didSync = false
    @State private var haptic = 0

    private var payload: SongArtVisualPresetsResponse {
        store.songArtVisualPresets ?? SongArtVisualPresetsResponse()
    }

    private var allPresets: [SongArtVisualPresetItem] {
        payload.builtins + payload.state.custom
    }

    private var motionAnim: Animation {
        reduceMotion ? .easeOut(duration: 0.14) : .snappy(duration: 0.20, extraBounce: 0)
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    presetsShelfSection

                    dimensionsSection

                    saveCustomSection
                }
                .padding(.horizontal, 18)
                .padding(.vertical, 14)
            }
            .scrollIndicators(.hidden)
            .scrollDismissesKeyboard(.interactively)
            .navigationTitle("画面参数与预设")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(isBusy ? "应用中…" : "应用") {
                        applyDraftAndDismiss()
                    }
                    .fontWeight(.semibold)
                    .disabled(isBusy)
                }
            }
        }
        .presentationDetents([.large])
        .presentationDragIndicator(.visible)
        .task {
            await store.loadSongArtVisualPresets(force: true)
            syncFromStore(force: true)
        }
        .sensoryFeedback(.impact(weight: .light), trigger: haptic)
    }

    // MARK: 1. One-tap Builtin & Custom Presets

    private var presetsShelfSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("我的预设")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(YinqiTheme.secondary)
                Spacer()
                if !draftParams.isAllAuto {
                    Button("重置为自动") {
                        haptic += 1
                        withAnimation(motionAnim) {
                            activePresetID = "preset_auto"
                            draftParams = .allAuto
                        }
                    }
                    .font(.caption.weight(.medium))
                    .foregroundStyle(YinqiTheme.amber)
                    .buttonStyle(.plain)
                }
            }

            SongArtFlowLayout(horizontalSpacing: 8, verticalSpacing: 8) {
                ForEach(allPresets) { preset in
                    let isSelected = activePresetID == preset.id
                    HStack(spacing: 5) {
                        Button {
                            haptic += 1
                            withAnimation(motionAnim) {
                                activePresetID = preset.id
                                draftParams = preset.params
                            }
                        } label: {
                            Text(preset.name)
                                .font(.system(size: 13, weight: isSelected ? .semibold : .regular))
                                .foregroundStyle(isSelected ? YinqiTheme.primaryButtonFg : YinqiTheme.primary)
                        }
                        .buttonStyle(.plain)

                        if !preset.builtin {
                            Button {
                                haptic += 1
                                deleteCustom(preset.id)
                            } label: {
                                Image(systemName: "xmark")
                                    .font(.system(size: 9.5, weight: .bold))
                                    .foregroundStyle(isSelected ? YinqiTheme.primaryButtonFg.opacity(0.75) : YinqiTheme.tertiary)
                                    .padding(2)
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("删除预设 \(preset.name)")
                        }
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 7)
                    .background(isSelected ? YinqiTheme.amber : YinqiTheme.surfaceSubtle, in: .capsule)
                }
            }
        }
    }

    // MARK: 2. 7 Free Visual Parameter Dimensions

    private var dimensionsSection: some View {
        VStack(alignment: .leading, spacing: 16) {
            ForEach(payload.catalog) { dim in
                VStack(alignment: .leading, spacing: 8) {
                    Text(dim.label)
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(YinqiTheme.secondary)

                    SongArtFlowLayout(horizontalSpacing: 8, verticalSpacing: 8) {
                        ForEach(dim.options) { opt in
                            let selected = draftParams.value(for: dim.key) == opt.key
                            Button {
                                haptic += 1
                                withAnimation(motionAnim) {
                                    draftParams.setValue(opt.key, for: dim.key)
                                    activePresetID = draftParams.isAllAuto ? "preset_auto" : "custom_draft"
                                }
                            } label: {
                                Text(opt.label)
                                    .font(.system(size: 13, weight: selected ? .semibold : .regular))
                                    .foregroundStyle(
                                        selected
                                            ? (opt.key == "auto" ? YinqiTheme.primary : YinqiTheme.primaryButtonFg)
                                            : YinqiTheme.secondary
                                    )
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 6.5)
                                    .background(
                                        selected
                                            ? (opt.key == "auto" ? YinqiTheme.primary.opacity(0.14) : YinqiTheme.amber)
                                            : YinqiTheme.surfaceSubtle,
                                        in: .capsule
                                    )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }
        }
    }

    // MARK: 3. Save Current Combo as Named Cloud Preset

    private var saveCustomSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            Rectangle()
                .fill(YinqiTheme.hairline)
                .frame(height: 0.5)

            Text("存为自定义预设（Web 与 iOS 同步）")
                .font(.caption.weight(.semibold))
                .foregroundStyle(YinqiTheme.secondary)

            HStack(spacing: 8) {
                TextField("起个名字，如：私服赤足坐姿", text: $newPresetName)
                    .font(.system(size: 14))
                    .foregroundStyle(YinqiTheme.primary)
                    .tint(YinqiTheme.amber)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 9)
                    .background(YinqiTheme.surfaceSubtle, in: .rect(cornerRadius: 10, style: .continuous))

                Button {
                    saveAsCustomPreset()
                } label: {
                    Text("保存预设")
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(YinqiTheme.primaryButtonFg)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 9)
                        .background(YinqiTheme.amber, in: .capsule)
                }
                .buttonStyle(.plain)
                .disabled(isBusy || newPresetName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                .opacity(newPresetName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? 0.45 : 1)
            }
        }
    }

    // MARK: Helpers

    private func syncFromStore(force: Bool = false) {
        guard force || !didSync else { return }
        didSync = true
        let cur = payload
        activePresetID = cur.state.activeId
        draftParams = cur.effectiveParams
    }

    private func applyDraftAndDismiss() {
        haptic += 1
        isBusy = true
        let chosenID = activePresetID
        let chosenParams = draftParams
        Task {
            defer { isBusy = false }
            let ok: Bool
            if allPresets.contains(where: { $0.id == chosenID && $0.params == chosenParams }) {
                ok = await store.selectSongArtVisualPreset(presetID: chosenID)
            } else {
                ok = await store.updateSongArtVisualPresetDraft(chosenParams)
            }
            if ok { dismiss() }
        }
    }

    private func saveAsCustomPreset() {
        let name = newPresetName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, !isBusy else { return }
        haptic += 1
        isBusy = true
        let params = draftParams
        Task {
            defer { isBusy = false }
            let ok = await store.saveCustomSongArtVisualPreset(name: name, params: params)
            if ok {
                newPresetName = ""
                syncFromStore(force: true)
            }
        }
    }

    private func deleteCustom(_ presetID: String) {
        guard !isBusy else { return }
        isBusy = true
        Task {
            defer { isBusy = false }
            let ok = await store.deleteCustomSongArtVisualPreset(presetID: presetID)
            if ok { syncFromStore(force: true) }
        }
    }
}
