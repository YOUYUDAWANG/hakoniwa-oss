import SwiftUI

/// Muse 1:1 圆角模态设置页（`frame_038`）：顶部居中标题 + 右上角圆形玻璃 `✕`，下方原生分组卡片，重后台配置统一下沉二级页。
struct SettingsView: View {
    @EnvironmentObject var model: AppModel
    @Environment(HakoniwaModel.self) private var life
    @EnvironmentObject var recorder: PhoneRecorder
    @EnvironmentObject var watch: WatchReceiver
    @Environment(\.hkPalette) private var palette
    @Environment(\.dismiss) private var dismiss
    @ObservedObject private var geofence = ChargingFlushAndGeofence.shared

    @State private var placeToMark: String?
    @State private var markPlaceError: String?
    @State private var confirmingLogout = false

    private static let placeNames = ["家", "研究室", "车站"]

    var body: some View {
        NavigationStack {
            List {
                // 1. 外观
                Section("外观") {
                    Picker("主题模式", selection: Binding(
                        get: { life.appearanceMode },
                        set: { next in
                            withAnimation(HakoniwaTheme.snappy) {
                                life.appearanceMode = next
                            }
                        }
                    )) {
                        ForEach(HakoniwaAppearanceMode.allCases) { mode in
                            Text(mode.title).tag(mode)
                        }
                    }
                    .pickerStyle(.segmented)
                    .listRowInsets(EdgeInsets(top: 10, leading: 14, bottom: 10, trailing: 14))
                }

                // 2. 对话用的模型（和对话页顶部名字里的是同一份）
                if life.owner {
                    Section("对话") {
                        NavigationLink {
                            ChatModelList()
                        } label: {
                            HStack(spacing: 12) {
                                Text("模型")
                                    .hkFont(15.5, .medium)
                                    .foregroundStyle(palette.inkPrimary)
                                Spacer(minLength: 8)
                                Text(life.activeModelName)
                                    .hkFont(14)
                                    .foregroundStyle(palette.inkMuted)
                                    .lineLimit(1)
                                    .truncationMode(.middle)
                            }
                        }
                        HStack(spacing: 16) {
                            Text("思考")
                                .hkFont(15.5, .medium)
                                .foregroundStyle(palette.inkPrimary)
                            Picker("思考挡位", selection: Binding(
                                get: { life.chatEffort },
                                set: { life.chatEffort = $0 }
                            )) {
                                ForEach(ChatEffortLevel.allCases) { level in
                                    Text(level.title).tag(level)
                                }
                            }
                            .pickerStyle(.segmented)
                            .labelsHidden()
                        }
                        .padding(.vertical, 2)
                    }
                }

                Section("账户") {
                    if life.owner {
                        HStack {
                            Label("通行密钥已解锁", systemImage: "checkmark.seal.fill")
                                .hkFont(15, .medium)
                                .foregroundStyle(palette.inkPrimary)
                            Spacer()
                            Menu {
                                Button("退出登录", role: .destructive) {
                                    confirmingLogout = true
                                }
                            } label: {
                                Image(systemName: "ellipsis").frame(width: 44, height: 44)
                            }
                            .tint(palette.inkSecondary)
                            .accessibilityLabel("账户操作")
                        }
                    } else {
                        Button {
                            Task { await life.loginWithPasskey() }
                        } label: {
                            Label("用面容与通行密钥解锁箱庭", systemImage: "faceid")
                                .hkFont(15.5, .semibold)
                                .foregroundStyle(palette.inkPrimary)
                        }
                    }
                    if let error = life.error {
                        Text(error)
                            .hkFont(13)
                            .foregroundStyle(palette.coral)
                    }
                }

                // 设备与高级
                Section {
                    NavigationLink {
                        List {
                            Section {
                                HStack(spacing: 8) {
                                    ForEach(Self.placeNames, id: \.self) { name in
                                        let saved = isSaved(name)
                                        SpaceActionPill(label: saved ? "✓ \(name)" : name, style: saved ? .recommended : .secondary) {
                                            HibiHaptics.light()
                                            placeToMark = name
                                        }
                                    }
                                    Spacer(minLength: 0)
                                }
                                .padding(.vertical, 4)
                            } footer: {
                                Text("人在当地点一下，记下常用坐标。")
                            }
                        }
                        .navigationTitle("常去的地方")
                    } label: {
                        Label("常去的地方", systemImage: "mappin.and.ellipse")
                            .foregroundStyle(palette.inkPrimary)
                    }

                    NavigationLink {
                        DeviceAndConnectionSettingsView()
                    } label: {
                        HStack(spacing: 12) {
                            Image(systemName: "applewatch.radiowaves.left.and.right")
                                .font(.system(size: 16, weight: .medium))
                                .foregroundStyle(palette.inkPrimary)
                                .frame(width: 24)
                            VStack(alignment: .leading, spacing: 2) {
                                Text("设备、采集与服务器")
                                    .hkFont(15.5, .medium)
                                    .foregroundStyle(palette.inkPrimary)
                                Text(deviceSubtitle)
                                    .hkFont(12.5)
                                    .foregroundStyle(model.hasSensoryWarning ? palette.coral : palette.inkMuted)
                            }
                            Spacer(minLength: 4)
                            if model.hasSensoryWarning || watch.watchRecording {
                                Circle()
                                    .fill(model.hasSensoryWarning ? palette.coral : palette.mint)
                                    .frame(width: 7, height: 7)
                            }
                        }
                        .padding(.vertical, 2)
                    }

                }
            }
            .listStyle(.insetGrouped)
            .scrollContentBackground(.hidden)
            .background(palette.canvas.ignoresSafeArea())
            .navigationTitle("设置")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button {
                        HibiHaptics.light()
                        dismiss()
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 14, weight: .semibold))
                    }
                    .accessibilityLabel("关闭设置")
                }
            }
        }
        .preferredColorScheme(palette.preferredColorScheme)
        .confirmationDialog(
            placeToMark.map { "把现在的位置记成「\($0)」？" } ?? "",
            isPresented: Binding(get: { placeToMark != nil }, set: { if !$0 { placeToMark = nil } }),
            titleVisibility: .visible,
            presenting: placeToMark
        ) { name in
            Button(isSaved(name) ? "换成现在的位置" : "记下") {
                if geofence.markCurrentLocation(as: name) {
                    HibiHaptics.success()
                } else {
                    HibiHaptics.warning()
                    markPlaceError = "暂时拿不到当前位置，请确认已开启定位权限后再试。"
                }
            }
            if let saved = geofence.places.first(where: { $0.name == name }) {
                Button("不再记这个地点", role: .destructive) {
                    geofence.removePlace(id: saved.id)
                }
            }
            Button("取消", role: .cancel) {}
        }
        .confirmationDialog("退出登录？", isPresented: $confirmingLogout, titleVisibility: .visible) {
            Button("退出登录", role: .destructive) {
                HibiHaptics.warning()
                Task { await life.logout() }
            }
            Button("取消", role: .cancel) {}
        } message: {
            Text("退出后将清除本机私密缓存，下次需要重新解锁。")
        }
        .alert("还没记下地点", isPresented: Binding(get: { markPlaceError != nil }, set: { if !$0 { markPlaceError = nil } })) {
            Button("知道了", role: .cancel) { markPlaceError = nil }
        } message: {
            Text(markPlaceError ?? "")
        }
    }

    private var deviceSubtitle: String {
        if model.hasSensoryWarning { return "有待同步项或权限需留意" }
        if watch.watchRecording { return "手表随身记录运行中" }
        return "手表记录、健康足迹与服务器地址"
    }

    private func isSaved(_ name: String) -> Bool {
        geofence.places.contains { $0.name == name }
    }
}

/// 二级页：手表采集诊断、后台开关、服务器与设备密钥（日常完全隐藏在设置深层）。
struct DeviceAndConnectionSettingsView: View {
    @EnvironmentObject var model: AppModel
    @Environment(HakoniwaModel.self) private var life
    @Environment(\.hkPalette) private var palette
    @State private var key = ""
    @State private var keySaved = false

    var body: some View {
        ScrollView(showsIndicators: false) {
            VStack(alignment: .leading, spacing: 24) {
                SensoryCheckupSection()
                NavigationLink {
                    SpeakerDuplexAcousticTestView()
                } label: {
                    HStack(spacing: 12) {
                        Image(systemName: "waveform")
                            .font(.system(size: 15, weight: .medium))
                            .foregroundStyle(palette.inkMuted)
                            .frame(width: 24)
                            .accessibilityHidden(true)
                        Text("实验 · 外放双讲声学自测")
                            .hkFont(15, .regular)
                            .foregroundStyle(palette.inkPrimary)
                        Spacer(minLength: 4)
                    }
                    .padding(.vertical, 2)
                }

                SpaceThinRule()

                VStack(alignment: .leading, spacing: 12) {
                    SpaceSectionTitle(title: "自动同步项")
                    Stepper("录音在本机保留 \(model.keepAudioDays) 天", value: $model.keepAudioDays, in: 1...90)
                        .hkFont(15, .regular, mono: true)
                    toggleRow("24h 录音仅 Wi-Fi 上传（不影响手表对讲）", isOn: $model.voiceUploadWifiOnly)
                    toggleRow("健康与节律", isOn: $model.healthOn)
                    toggleRow("足迹与停留地点", isOn: $model.placesOn)
                    toggleRow("相册时间与地点", isOn: $model.photosOn)
                    toggleRow("系统日历与提醒", isOn: $model.calendarOn)
                }

                SpaceThinRule()

                VStack(alignment: .leading, spacing: 10) {
                    SpaceSectionTitle(title: "服务器连接")
                    TextField("地址", text: $model.server)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .hkFont(14.5, .regular, mono: true)
                        .padding(12)
                        .background(palette.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                    SecureField(model.apiKey.isEmpty ? "设备密钥（hk_ 开头）" : "已保存，要换就粘贴新的", text: $key)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .hkFont(14.5)
                        .padding(12)
                        .background(palette.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                    HStack(spacing: 12) {
                        SpaceActionPill(label: key.isEmpty ? "重新连接" : "保存并连接", style: .secondary) {
                            HibiHaptics.light()
                            if !key.isEmpty {
                                model.apiKey = key
                                key = ""
                                keySaved = true
                            }
                            reconnect()
                        }
                        if keySaved {
                            Text("已保存").hkFont(13).foregroundStyle(palette.mint)
                        }
                    }
                }
            }
            .padding(.horizontal, 18)
            .padding(.top, 10)
            .padding(.bottom, 32)
        }
        .scrollDismissesKeyboard(.interactively)
        .hkKeyboardDismissToolbar()
        .background(palette.canvas.ignoresSafeArea())
        .navigationTitle("设备与连接")
        .navigationBarTitleDisplayMode(.inline)
    }

    private func toggleRow(_ title: String, isOn: Binding<Bool>) -> some View {
        Toggle(isOn: isOn) {
            Text(title).hkFont(15).foregroundStyle(palette.inkPrimary)
        }
        .tint(palette.accent)
    }

    private func reconnect() {
        Task {
            await life.connect(server: model.server, key: model.apiKey)
            await model.refreshVoiceStatus()
        }
    }
}
