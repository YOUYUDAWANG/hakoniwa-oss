import SwiftUI

/// 曲绘评价、正负向「标感觉」快标与一键畸形标注面板（播放器曲绘态与曲绘画册大图共用）。
struct SongArtDefectSheet: View {
    private enum SubmitAction {
        case saveOnly
        case archiveDefect
    }

    let imageID: Int
    let songID: String?
    let initialRating: Int
    let initialTasteTags: [String]
    let initialDefects: [String]
    let store: YinqiStore
    var onSaved: ((_ rating: Int, _ defects: [String], _ archived: Bool) -> Void)? = nil
    var onSavedFeedback: ((_ rating: Int, _ tasteTags: [String], _ defects: [String], _ archived: Bool) -> Void)? = nil
    var onDismiss: () -> Void = {}

    @State private var selectedRating: Int
    @State private var selectedTasteTags: Set<String>
    @State private var selectedDefects: Set<String>
    @State private var submitting: SubmitAction?
    @State private var haptic = 0

    private static let ratingTiers: [(value: Int, label: String, isBad: Bool)] = [
        (1, "很差", true),
        (2, "不好", true),
        (3, "普通", false),
        (4, "好", false),
        (5, "很好", false)
    ]

    private let defectRed = Color(red: 217 / 255, green: 56 / 255, blue: 72 / 255)
    private let negRose = Color(red: 235 / 255, green: 118 / 255, blue: 126 / 255)

    init(
        imageID: Int,
        songID: String? = nil,
        initialRating: Int = 0,
        initialTasteTags: [String] = [],
        initialDefects: [String] = [],
        store: YinqiStore,
        onSaved: ((_ rating: Int, _ defects: [String], _ archived: Bool) -> Void)? = nil,
        onSavedFeedback: ((_ rating: Int, _ tasteTags: [String], _ defects: [String], _ archived: Bool) -> Void)? = nil,
        onDismiss: @escaping () -> Void = {}
    ) {
        self.imageID = imageID
        self.songID = songID
        self.initialRating = initialRating
        self.initialTasteTags = initialTasteTags
        self.initialDefects = initialDefects
        self.store = store
        self.onSaved = onSaved
        self.onSavedFeedback = onSavedFeedback
        self.onDismiss = onDismiss
        _selectedRating = State(initialValue: initialRating)
        _selectedTasteTags = State(initialValue: Set(initialTasteTags))
        _selectedDefects = State(initialValue: Set(initialDefects))
    }

    private var canArchiveDefect: Bool { !selectedDefects.isEmpty && submitting == nil }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                HStack {
                    Text("评价与标感觉")
                        .font(.system(size: 16, weight: .bold))
                        .foregroundStyle(.white)
                    Spacer()
                    Button {
                        haptic += 1
                        onDismiss()
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(.white.opacity(0.88))
                            .frame(width: 34, height: 34)
                            .glassEffect(.regular.interactive(), in: .circle)
                            .frame(width: 44, height: 44)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .disabled(submitting != nil)
                    .accessibilityLabel("关闭")
                }

                // 5 档好感评分（好以上自动收藏）
                HStack(spacing: 6) {
                    ForEach(Self.ratingTiers, id: \.value) { tier in
                        let active = selectedRating == tier.value
                        Button {
                            haptic += 1
                            selectedRating = active ? 0 : tier.value
                        } label: {
                            Text(tier.label)
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundStyle(
                                    active
                                        ? (tier.isBad ? .white : Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255))
                                        : .white.opacity(0.86)
                                )
                                .frame(maxWidth: .infinity)
                                .frame(height: 38)
                                .background(
                                    active
                                        ? (tier.isBad ? defectRed : YinqiTheme.amberOnDark)
                                        : Color.white.opacity(0.10),
                                    in: .rect(cornerRadius: 11, style: .continuous)
                                )
                        }
                        .buttonStyle(.plain)
                    }
                }

                // 7 个正向感觉快标（反哺私人美学 DNA）
                HStack {
                    Text("戳中感觉")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.white.opacity(0.64))
                    Spacer()
                    let posCount = SongArtTasteTag.positiveTags.filter { selectedTasteTags.contains($0.rawValue) }.count
                    if posCount > 0 {
                        Text("已选 \(posCount)")
                            .font(.caption.weight(.semibold).monospacedDigit())
                            .foregroundStyle(YinqiTheme.amberOnDark)
                    }
                }

                SongArtFlowLayout(horizontalSpacing: 8, verticalSpacing: 8) {
                    ForEach(SongArtTasteTag.positiveTags) { tag in
                        let active = selectedTasteTags.contains(tag.rawValue)
                        Button {
                            haptic += 1
                            if active {
                                selectedTasteTags.remove(tag.rawValue)
                            } else {
                                selectedTasteTags.insert(tag.rawValue)
                            }
                        } label: {
                            Text(tag.label)
                                .font(.system(size: 13, weight: active ? .bold : .medium))
                                .foregroundStyle(active ? Color(red: 1.0, green: 0.95, blue: 0.84) : .white.opacity(0.86))
                                .padding(.horizontal, 12)
                                .padding(.vertical, 7)
                                .background(
                                    active ? YinqiTheme.amberOnDark.opacity(0.28) : Color.white.opacity(0.09),
                                    in: .capsule
                                )
                                .overlay(
                                    Capsule().strokeBorder(
                                        active ? YinqiTheme.amberOnDark.opacity(0.72) : Color.white.opacity(0.12),
                                        lineWidth: active ? 1 : 0.5
                                    )
                                )
                        }
                        .buttonStyle(.plain)
                    }
                }

                // 6 个负向避雷快标（自动汇聚进近期防雷提醒）
                Text("风格/比例避雷")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.white.opacity(0.64))

                SongArtFlowLayout(horizontalSpacing: 8, verticalSpacing: 8) {
                    ForEach(SongArtTasteTag.negativeTags) { tag in
                        let active = selectedTasteTags.contains(tag.rawValue)
                        Button {
                            haptic += 1
                            if active {
                                selectedTasteTags.remove(tag.rawValue)
                            } else {
                                selectedTasteTags.insert(tag.rawValue)
                            }
                        } label: {
                            Text(tag.label)
                                .font(.system(size: 13, weight: active ? .bold : .medium))
                                .foregroundStyle(active ? Color(red: 1.0, green: 0.86, blue: 0.88) : .white.opacity(0.84))
                                .padding(.horizontal, 12)
                                .padding(.vertical, 7)
                                .background(
                                    active ? negRose.opacity(0.30) : Color.white.opacity(0.09),
                                    in: .capsule
                                )
                                .overlay(
                                    Capsule().strokeBorder(
                                        active ? negRose.opacity(0.75) : Color.white.opacity(0.12),
                                        lineWidth: active ? 1 : 0.5
                                    )
                                )
                        }
                        .buttonStyle(.plain)
                    }
                }

                // 7 个锁定畸形标签
                HStack {
                    Text("畸形标签（可一键归档）")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.white.opacity(0.64))
                    Spacer()
                    if !selectedDefects.isEmpty {
                        Text("已选 \(selectedDefects.count) 项")
                            .font(.caption.weight(.semibold).monospacedDigit())
                            .foregroundStyle(Color(red: 1.0, green: 0.56, blue: 0.60))
                    }
                }

                SongArtFlowLayout(horizontalSpacing: 8, verticalSpacing: 8) {
                    ForEach(SongArtDefectTag.allCases) { tag in
                        let active = selectedDefects.contains(tag.rawValue)
                        Button {
                            haptic += 1
                            if active {
                                selectedDefects.remove(tag.rawValue)
                            } else {
                                selectedDefects.insert(tag.rawValue)
                                if selectedRating == 0 || selectedRating >= 3 {
                                    selectedRating = 2
                                }
                            }
                        } label: {
                            Text(tag.label)
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundStyle(active ? Color(red: 1.0, green: 0.80, blue: 0.82) : .white.opacity(0.86))
                                .padding(.horizontal, 12)
                                .padding(.vertical, 7)
                                .background(
                                    active ? defectRed.opacity(0.36) : Color.white.opacity(0.09),
                                    in: .capsule
                                )
                                .overlay(
                                    Capsule().strokeBorder(
                                        active ? Color(red: 1.0, green: 0.48, blue: 0.52) : Color.white.opacity(0.12),
                                        lineWidth: active ? 1 : 0.5
                                    )
                                )
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
            .padding(.horizontal, 18)
            .padding(.top, 14)
            .padding(.bottom, 12)
        }
        .safeAreaInset(edge: .bottom) {
            // 双动作固定底栏：保存评价 / 标畸形并归档，始终完整可见不裁切
            HStack(spacing: 10) {
                Button {
                    submit(action: .saveOnly)
                } label: {
                    HStack(spacing: 6) {
                        if submitting == .saveOnly {
                            ProgressView().controlSize(.small).tint(.white)
                        }
                        Text(selectedDefects.isEmpty ? "保存评价" : "仅保存标注")
                            .font(.system(size: 14, weight: .semibold))
                    }
                    .foregroundStyle(.white)
                    .frame(maxWidth: .infinity)
                    .frame(height: 44)
                    .background(
                        selectedDefects.isEmpty ? Color.white.opacity(0.20) : Color.white.opacity(0.13),
                        in: .capsule
                    )
                }
                .buttonStyle(.plain)
                .disabled(submitting != nil)

                Button {
                    submit(action: .archiveDefect)
                } label: {
                    HStack(spacing: 6) {
                        if submitting == .archiveDefect {
                            ProgressView().controlSize(.small).tint(.white)
                        } else {
                            Image(systemName: "flag.fill")
                                .font(.system(size: 12, weight: .bold))
                        }
                        Text("标畸形并归档")
                            .font(.system(size: 14, weight: .bold))
                    }
                    .foregroundStyle(.white.opacity(selectedDefects.isEmpty ? 0.48 : 1.0))
                    .frame(maxWidth: .infinity)
                    .frame(height: 44)
                    .background(defectRed.opacity(selectedDefects.isEmpty ? 0.34 : 1.0), in: .capsule)
                }
                .buttonStyle(.plain)
                .disabled(!canArchiveDefect)
            }
            .padding(.horizontal, 18)
            .padding(.top, 10)
            .padding(.bottom, 14)
            .background(.ultraThinMaterial)
        }
        .scrollIndicators(.hidden)
        .scrollBounceBehavior(.basedOnSize)
        .preferredColorScheme(.dark)
        .sensoryFeedback(.impact(weight: .light), trigger: haptic)
    }

    private func submit(action: SubmitAction) {
        guard submitting == nil else { return }
        let archive = (action == .archiveDefect)
        if archive && selectedDefects.isEmpty { return }
        haptic += 1
        submitting = action
        let orderedTaste = SongArtTasteTag.normalized(Array(selectedTasteTags))
        let orderedDefects = SongArtDefectTag.allCases.map(\.rawValue).filter { selectedDefects.contains($0) }
        let finalRating: Int = {
            if archive {
                return selectedRating > 0 ? min(selectedRating, 2) : 1
            }
            return selectedRating
        }()
        Task {
            let ok = await store.saveSongArtFeedback(
                imageID: imageID,
                tasteTags: orderedTaste,
                defectTags: orderedDefects,
                rating: finalRating,
                archive: archive,
                songID: songID
            )
            submitting = nil
            if ok {
                onSaved?(finalRating, orderedDefects, archive)
                onSavedFeedback?(finalRating, orderedTaste, orderedDefects, archive)
                onDismiss()
            }
        }
    }
}
