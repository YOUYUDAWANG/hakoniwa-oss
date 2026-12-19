import Nuke
import NukeUI
import SwiftUI

// MARK: - L2 Cast Picker & Character Reference Deck Sheet

struct SongArtCastPickerSheet: View {
    let song: Song
    @Bindable var store: YinqiStore

    @Environment(\.dismiss) private var dismiss
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    @State private var subject: SongArtSubjectMode = .song
    @State private var countMode: SongArtCastCountMode = .auto
    @State private var selectedCast: [String: [String]?] = [:]
    @State private var favorites: Set<String> = []
    @State private var searchQuery = ""
    @State private var tryRoles: [SongArtLineupRole] = []
    @State private var expandedUnits: Set<String> = []

    // Collapsible Character Reference Deck (max 6 looks)
    @State private var isDeckExpanded = false
    @State private var deckQuery = ""
    @State private var deckSearchResults: [SongArtDeckCandidate] = []
    @State private var isSearchingDeck = false
    @State private var selectedDeckImageIDs: [Int] = []
    @State private var selectedDeckImageURLs: [String] = []
    @State private var deckCharacterName = ""
    @State private var isSavingDeck = false

    @State private var isSaving = false
    @State private var didSync = false
    @State private var haptic = 0

    private var catalog: SongArtCastCatalog {
        if let c = store.songArtSettings?.castCatalog, !c.allUnits.isEmpty {
            return c
        }
        return .fallbackDemo
    }

    private var filteredUnits: [SongArtCastOption] {
        catalog.search(searchQuery)
    }

    private var allDeckCandidates: [SongArtDeckCandidate] {
        var seen = Set<String>()
        var merged: [SongArtDeckCandidate] = []
        for c in deckSearchResults + (store.currentSongArtDeck?.candidates ?? []) {
            if seen.insert(c.id).inserted {
                merged.append(c)
            }
        }
        return merged
    }

    private var motionAnim: Animation {
        reduceMotion ? .easeOut(duration: 0.14) : .snappy(duration: 0.20, extraBounce: 0)
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 20) {
                    subjectModeSection

                    if subject == .cast || subject == .mix || subject == .character {
                        castCountSection
                    }

                    tryMixBuilderSection

                    if !store.songArtLineups.isEmpty {
                        savedLineupsSection
                    }

                    catalogSearchAndListSection

                    deckDisclosureSection
                }
                .padding(.horizontal, 18)
                .padding(.vertical, 14)
            }
            .scrollIndicators(.hidden)
            .scrollDismissesKeyboard(.interactively)
            .navigationTitle("画谁")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(isSaving ? "保存中…" : "完成") {
                        saveAndDismiss()
                    }
                    .fontWeight(.semibold)
                    .disabled(isSaving)
                }
            }
        }
        .presentationDetents([.large])
        .presentationDragIndicator(.visible)
        .task {
            await store.loadSongArtSettingsIfNeeded()
            async let lineupsTask: Void = store.loadSongArtLineups()
            async let deckTask: Void = store.loadSongArtDeck(for: song)
            _ = await (lineupsTask, deckTask)
            syncFromStore()
        }
        .sensoryFeedback(.impact(weight: .light), trigger: haptic)
    }

    // MARK: 6 Subject Modes

    private var subjectModeSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            sectionHeader("选角模式")
            SongArtFlowLayout(horizontalSpacing: 8, verticalSpacing: 8) {
                ForEach(SongArtSubjectMode.allCases) { mode in
                    let active = subject == mode
                    Button {
                        haptic += 1
                        withAnimation(motionAnim) {
                            subject = mode
                        }
                    } label: {
                        Text(mode.label)
                            .font(.system(size: 13.5, weight: active ? .semibold : .regular))
                            .foregroundStyle(active ? YinqiTheme.primaryButtonFg : YinqiTheme.primary)
                            .padding(.horizontal, 13)
                            .padding(.vertical, 7)
                            .background(active ? YinqiTheme.amber : YinqiTheme.surfaceSubtle, in: .capsule)
                    }
                    .buttonStyle(.plain)
                }
            }
        }
    }

    // MARK: Cast Count Mode

    private var castCountSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            sectionHeader("出场人数")
            HStack(spacing: 8) {
                ForEach(SongArtCastCountMode.allCases) { mode in
                    let active = countMode == mode
                    Button {
                        haptic += 1
                        withAnimation(motionAnim) {
                            countMode = mode
                        }
                    } label: {
                        Text(mode.label)
                            .font(.system(size: 13, weight: active ? .semibold : .regular))
                            .foregroundStyle(active ? YinqiTheme.primary : YinqiTheme.secondary)
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 7)
                            .background(
                                active ? YinqiTheme.amber.opacity(0.16) : YinqiTheme.surfaceSubtle,
                                in: .capsule
                            )
                    }
                    .buttonStyle(.plain)
                }
            }
        }
    }

    // MARK: Try-Mix Builder (2-4 Characters)

    private var tryMixBuilderSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                sectionHeader("试搭一组（2–4 人）")
                Spacer()
                if !tryRoles.isEmpty {
                    Button("清空") {
                        haptic += 1
                        withAnimation(motionAnim) { tryRoles.removeAll() }
                    }
                    .font(.system(size: 12.5))
                    .foregroundStyle(YinqiTheme.secondary)
                    .buttonStyle(.plain)
                }
            }

            if tryRoles.isEmpty {
                HStack(spacing: 10) {
                    Text("从下方点选 2–4 位角色，或随机试搭")
                        .font(.system(size: 13))
                        .foregroundStyle(YinqiTheme.secondary)
                    Spacer()
                    Button {
                        haptic += 1
                        rollRandomTryRoles()
                    } label: {
                        Text("随手搭一组")
                            .font(.system(size: 12.5, weight: .semibold))
                            .foregroundStyle(YinqiTheme.amber)
                    }
                    .buttonStyle(.plain)
                }
            } else {
                SongArtFlowLayout(horizontalSpacing: 8, verticalSpacing: 8) {
                    ForEach(tryRoles) { role in
                        Button {
                            haptic += 1
                            withAnimation(motionAnim) {
                                tryRoles.removeAll { $0.id == role.id }
                            }
                        } label: {
                            HStack(spacing: 4) {
                                Text(role.name)
                                    .font(.system(size: 13, weight: .medium))
                                Image(systemName: "xmark")
                                    .font(.system(size: 9.5, weight: .semibold))
                                    .foregroundStyle(YinqiTheme.secondary)
                            }
                            .foregroundStyle(YinqiTheme.primary)
                            .padding(.horizontal, 11)
                            .padding(.vertical, 6)
                            .background(YinqiTheme.surfaceSubtle, in: .capsule)
                        }
                        .buttonStyle(.plain)
                    }
                }

                if tryRoles.count >= 2 {
                    HStack(spacing: 14) {
                        Button {
                            haptic += 1
                            applyLineup(SongArtLineup(roles: tryRoles))
                        } label: {
                            Text("用这组画")
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundStyle(YinqiTheme.onAmber)
                                .padding(.horizontal, 14)
                                .padding(.vertical, 7)
                                .background(YinqiTheme.amber, in: .capsule)
                        }
                        .buttonStyle(.plain)

                        Button {
                            haptic += 1
                            let roles = tryRoles
                            Task { _ = await store.saveSongArtLineup(operation: "add", roles: roles) }
                        } label: {
                            Text("存为收藏阵容")
                                .font(.system(size: 13, weight: .medium))
                                .foregroundStyle(YinqiTheme.amber)
                        }
                        .buttonStyle(.plain)
                        Spacer()
                    }
                }
            }
        }
    }

    // MARK: Synced Favorite Lineups

    private var savedLineupsSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            sectionHeader("收藏阵容")
            VStack(spacing: 0) {
                ForEach(store.songArtLineups) { lineup in
                    HStack(spacing: 10) {
                        Button {
                            haptic += 1
                            applyLineup(lineup)
                        } label: {
                            HStack {
                                Text(lineup.displayLabel)
                                    .font(.system(size: 13.5, weight: .medium))
                                    .foregroundStyle(YinqiTheme.primary)
                                    .lineLimit(1)
                                Spacer()
                                Text("选用")
                                    .font(.system(size: 12, weight: .medium))
                                    .foregroundStyle(YinqiTheme.amber)
                            }
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)

                        Button {
                            haptic += 1
                            Task { _ = await store.saveSongArtLineup(operation: "remove", roles: lineup.roles) }
                        } label: {
                            Image(systemName: "trash")
                                .font(.system(size: 12))
                                .foregroundStyle(YinqiTheme.tertiary)
                                .padding(6)
                        }
                        .buttonStyle(.plain)
                    }
                    .padding(.vertical, 9)

                    Rectangle()
                        .fill(YinqiTheme.hairline)
                        .frame(height: 0.5)
                }
            }
        }
    }

    // MARK: Search & Cast Directory

    private var catalogSearchAndListSection: some View {
        VStack(alignment: .leading, spacing: 10) {
            sectionHeader("作品与成员")

            HStack(spacing: 8) {
                Image(systemName: "magnifyingglass")
                    .font(.system(size: 13))
                    .foregroundStyle(YinqiTheme.tertiary)
                TextField("搜作品、乐队或角色名", text: $searchQuery)
                    .font(.system(size: 14))
                    .foregroundStyle(YinqiTheme.primary)
                    .tint(YinqiTheme.amber)
                if !searchQuery.isEmpty {
                    Button {
                        searchQuery = ""
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .font(.system(size: 14))
                            .foregroundStyle(YinqiTheme.tertiary)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(YinqiTheme.surfaceSubtle, in: .rect(cornerRadius: 10, style: .continuous))

            VStack(spacing: 0) {
                ForEach(filteredUnits) { unit in
                    castUnitRow(unit: unit)
                    Rectangle()
                        .fill(YinqiTheme.hairline)
                        .frame(height: 0.5)
                }
            }
        }
    }

    private func castUnitRow(unit: SongArtCastOption) -> some View {
        let isTeamSelected = selectedCast.keys.contains(unit.key)
        let isExpanded = expandedUnits.contains(unit.key) || !searchQuery.isEmpty

        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 10) {
                Button {
                    haptic += 1
                    withAnimation(motionAnim) {
                        toggleUnitSelection(unit)
                    }
                } label: {
                    HStack(spacing: 8) {
                        Image(systemName: isTeamSelected ? "checkmark.circle.fill" : "circle")
                            .font(.system(size: 16))
                            .foregroundStyle(isTeamSelected ? YinqiTheme.amber : YinqiTheme.tertiary)
                        Text(unit.label)
                            .font(.system(size: 14.5, weight: isTeamSelected ? .semibold : .medium))
                            .foregroundStyle(YinqiTheme.primary)
                    }
                }
                .buttonStyle(.plain)

                Spacer()

                if !unit.members.isEmpty {
                    Button {
                        haptic += 1
                        withAnimation(motionAnim) {
                            if expandedUnits.contains(unit.key) {
                                expandedUnits.remove(unit.key)
                            } else {
                                expandedUnits.insert(unit.key)
                            }
                        }
                    } label: {
                        HStack(spacing: 4) {
                            Text("\(unit.members.count) 人")
                                .font(.system(size: 12))
                                .foregroundStyle(YinqiTheme.secondary)
                            Image(systemName: isExpanded ? "chevron.up" : "chevron.down")
                                .font(.system(size: 10, weight: .semibold))
                                .foregroundStyle(YinqiTheme.tertiary)
                        }
                        .padding(.vertical, 4)
                    }
                    .buttonStyle(.plain)
                }
            }

            if isExpanded && !unit.members.isEmpty {
                SongArtFlowLayout(horizontalSpacing: 8, verticalSpacing: 8) {
                    ForEach(unit.members) { member in
                        let role = SongArtLineupRole(team: unit.key, name: member.name)
                        let inTry = tryRoles.contains(role)
                        let inCast = isMemberSelected(team: unit.key, name: member.name)
                        let isFav = favorites.contains(member.name)

                        HStack(spacing: 4) {
                            Button {
                                haptic += 1
                                withAnimation(motionAnim) {
                                    toggleMemberSelection(unit: unit, member: member)
                                }
                            } label: {
                                Text(member.name)
                                    .font(.system(size: 12.5, weight: (inCast || inTry) ? .semibold : .regular))
                                    .foregroundStyle(
                                        (inCast || inTry)
                                            ? YinqiTheme.amber
                                            : YinqiTheme.primary.opacity(0.86)
                                    )
                            }
                            .buttonStyle(.plain)

                            Button {
                                haptic += 1
                                if isFav { favorites.remove(member.name) } else { favorites.insert(member.name) }
                            } label: {
                                Image(systemName: isFav ? "star.fill" : "star")
                                    .font(.system(size: 10))
                                    .foregroundStyle(isFav ? YinqiTheme.amber : YinqiTheme.tertiary)
                            }
                            .buttonStyle(.plain)
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background(
                            (inCast || inTry) ? YinqiTheme.amber.opacity(0.14) : YinqiTheme.surfaceSubtle,
                            in: .capsule
                        )
                    }
                }
                .padding(.leading, 24)
            }
        }
        .padding(.vertical, 10)
    }

    // MARK: Collapsible Character Reference Deck (Max 6 Looks)

    private var deckDisclosureSection: some View {
        let deck = store.currentSongArtDeck
        let summary = deck?.active.summaryLabel ?? "自动识别"

        return DisclosureGroup(isExpanded: $isDeckExpanded) {
            VStack(alignment: .leading, spacing: 12) {
                HStack(spacing: 8) {
                    TextField("搜角色立绘名…", text: $deckQuery)
                        .font(.system(size: 13.5))
                        .foregroundStyle(YinqiTheme.primary)
                        .tint(YinqiTheme.amber)
                        .submitLabel(.search)
                        .onSubmit { performDeckSearch() }
                        .padding(.horizontal, 11)
                        .padding(.vertical, 7)
                        .background(YinqiTheme.surfaceSubtle, in: .rect(cornerRadius: 9, style: .continuous))

                    Button {
                        performDeckSearch()
                    } label: {
                        Text(isSearchingDeck ? "搜索中" : "搜立绘")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(YinqiTheme.amber)
                    }
                    .buttonStyle(.plain)
                    .disabled(isSearchingDeck)
                }

                TextField("角色名（用于锁定时标记）", text: $deckCharacterName)
                    .font(.system(size: 13))
                    .foregroundStyle(YinqiTheme.primary)
                    .tint(YinqiTheme.amber)
                    .padding(.horizontal, 11)
                    .padding(.vertical, 7)
                    .background(YinqiTheme.surfaceSubtle, in: .rect(cornerRadius: 9, style: .continuous))

                HStack {
                    Text("已选形象 \(selectedDeckCount)/\(SongArtDeckResponse.maxLockedLooks)")
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(YinqiTheme.secondary)
                    Spacer()
                    if store.isLoadingSongArtDeck {
                        ProgressView().controlSize(.small)
                    }
                }

                if !allDeckCandidates.isEmpty {
                    let cols = Array(repeating: GridItem(.flexible(), spacing: 8), count: 3)
                    LazyVGrid(columns: cols, spacing: 8) {
                        ForEach(allDeckCandidates) { cand in
                            deckCandidateTile(cand)
                        }
                    }
                } else {
                    Text("输入角色名搜索参考立绘，最多勾选 6 套轮换使用")
                        .font(.system(size: 12.5))
                        .foregroundStyle(YinqiTheme.secondary)
                }

                HStack(spacing: 10) {
                    Button {
                        saveDeck(scope: "song")
                    } label: {
                        Text("锁给本曲")
                            .font(.system(size: 12.5, weight: .semibold))
                            .foregroundStyle(Color(red: 17 / 255, green: 17 / 255, blue: 16 / 255))
                            .padding(.horizontal, 12)
                            .padding(.vertical, 7)
                            .background(YinqiTheme.amber, in: .capsule)
                    }
                    .buttonStyle(.plain)
                    .disabled(isSavingDeck || selectedDeckCount == 0)

                    if deck?.canLockArtist == true {
                        Button {
                            saveDeck(scope: "artist")
                        } label: {
                            Text("记住歌手")
                                .font(.system(size: 12.5, weight: .medium))
                                .foregroundStyle(YinqiTheme.primary)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 7)
                                .background(YinqiTheme.surfaceSubtle, in: .capsule)
                        }
                        .buttonStyle(.plain)
                        .disabled(isSavingDeck || selectedDeckCount == 0)
                    }

                    Spacer()

                    Button {
                        saveDeck(scope: "clear")
                    } label: {
                        Text("恢复自动")
                            .font(.system(size: 12.5, weight: .medium))
                            .foregroundStyle(YinqiTheme.secondary)
                    }
                    .buttonStyle(.plain)
                    .disabled(isSavingDeck)
                }
            }
            .padding(.top, 10)
        } label: {
            HStack {
                Text("角色参考底牌 Deck")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(YinqiTheme.primary)
                Spacer()
                Text(summary)
                    .font(.system(size: 12.5))
                    .foregroundStyle(deck?.active.isLocked == true ? YinqiTheme.amber : YinqiTheme.secondary)
                    .lineLimit(1)
            }
        }
        .tint(YinqiTheme.secondary)
    }

    private func deckCandidateTile(_ cand: SongArtDeckCandidate) -> some View {
        let selected = isDeckCandidateSelected(cand)
        let imgURL = resolveSongArtMediaURL(cand.thumbUrl.isEmpty ? cand.url : cand.thumbUrl, http: store.library.http)

        return Button {
            haptic += 1
            toggleDeckCandidate(cand)
        } label: {
            ZStack(alignment: .topTrailing) {
                LazyImage(url: imgURL) { state in
                    if let img = state.image {
                        img.resizable().scaledToFill()
                    } else {
                        YinqiTheme.surfaceSubtle
                    }
                }
                .pipeline(store.library.imagePipeline)
                .frame(height: 112)
                .frame(maxWidth: .infinity)
                .clipped()

                if selected {
                    Image(systemName: "checkmark.circle.fill")
                        .font(.system(size: 16))
                        .foregroundStyle(YinqiTheme.amber)
                        .background(Color.black.opacity(0.6), in: .circle)
                        .padding(6)
                }
            }
            .clipShape(.rect(cornerRadius: 10, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .strokeBorder(selected ? YinqiTheme.amber : YinqiTheme.hairline, lineWidth: selected ? 1.5 : 0.5)
            )
        }
        .buttonStyle(.plain)
    }

    // MARK: Helpers

    private func sectionHeader(_ title: String) -> some View {
        Text(title)
            .font(.system(size: 12.5, weight: .semibold))
            .foregroundStyle(YinqiTheme.secondary)
    }

    private var selectedDeckCount: Int {
        selectedDeckImageIDs.count + selectedDeckImageURLs.count
    }

    private func isDeckCandidateSelected(_ cand: SongArtDeckCandidate) -> Bool {
        if let id = cand.imageId {
            return selectedDeckImageIDs.contains(id)
        }
        let u = cand.url.isEmpty ? cand.sourceUrl : cand.url
        return !u.isEmpty && selectedDeckImageURLs.contains(u)
    }

    private func toggleDeckCandidate(_ cand: SongArtDeckCandidate) {
        if let id = cand.imageId {
            if let idx = selectedDeckImageIDs.firstIndex(of: id) {
                selectedDeckImageIDs.remove(at: idx)
            } else if selectedDeckCount < SongArtDeckResponse.maxLockedLooks {
                selectedDeckImageIDs.append(id)
            }
        } else {
            let u = cand.url.isEmpty ? cand.sourceUrl : cand.url
            guard !u.isEmpty else { return }
            if let idx = selectedDeckImageURLs.firstIndex(of: u) {
                selectedDeckImageURLs.remove(at: idx)
            } else if selectedDeckCount < SongArtDeckResponse.maxLockedLooks {
                selectedDeckImageURLs.append(u)
            }
        }
        if deckCharacterName.isEmpty && !cand.label.isEmpty {
            deckCharacterName = cand.label.components(separatedBy: " · ").first ?? cand.label
        }
    }

    private func isMemberSelected(team: String, name: String) -> Bool {
        guard let listOpt = selectedCast[team] else { return false }
        guard let list = listOpt else { return true }
        return list.contains(name)
    }

    private func toggleUnitSelection(_ unit: SongArtCastOption) {
        let res = SongArtCastCatalog.toggleUnit(
            unit.key,
            in: selectedCast,
            currentSubject: subject.rawValue
        )
        selectedCast = res.cast
        subject = SongArtSubjectMode(rawValue: res.subject) ?? .song
    }

    private func toggleMemberSelection(unit: SongArtCastOption, member: SongArtCastMember) {
        let role = SongArtLineupRole(team: unit.key, name: member.name)
        if let idx = tryRoles.firstIndex(of: role) {
            tryRoles.remove(at: idx)
        } else if tryRoles.count < 4 {
            tryRoles.append(role)
        }

        let res = SongArtCastCatalog.toggleMember(
            team: unit.key,
            name: member.name,
            allMembers: unit.members.map(\.name),
            in: selectedCast,
            currentSubject: subject.rawValue
        )
        selectedCast = res.cast
        subject = SongArtSubjectMode(rawValue: res.subject) ?? .song
    }

    private func rollRandomTryRoles() {
        let draft = SongArtIdeaGenerator.generate(
            kind: .encounter,
            catalog: catalog,
            favorites: Array(favorites),
            song: song
        )
        withAnimation(motionAnim) {
            tryRoles = Array(draft.roles.prefix(4))
        }
    }

    private func applyLineup(_ lineup: SongArtLineup) {
        var dict: [String: [String]?] = [:]
        for (team, members) in lineup.asCastDictionary {
            dict[team] = members
        }
        withAnimation(motionAnim) {
            selectedCast = dict
            subject = dict.keys.count > 1 ? .mix : .cast
            tryRoles = Array(lineup.roles.prefix(4))
        }
    }

    private func performDeckSearch() {
        let clean = deckQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return }
        haptic += 1
        isSearchingDeck = true
        Task {
            defer { isSearchingDeck = false }
            deckSearchResults = await store.searchSongArtDeck(for: song, query: clean)
        }
    }

    private func saveDeck(scope: String) {
        haptic += 1
        isSavingDeck = true
        Task {
            defer { isSavingDeck = false }
            let ok = await store.saveSongArtDeck(
                for: song,
                scope: scope,
                characterName: deckCharacterName.trimmingCharacters(in: .whitespacesAndNewlines),
                imageIDs: scope == "clear" ? [] : selectedDeckImageIDs,
                imageURLs: scope == "clear" ? [] : selectedDeckImageURLs,
                clearArtist: scope == "clear"
            )
            if ok && scope == "clear" {
                selectedDeckImageIDs = []
                selectedDeckImageURLs = []
            }
        }
    }

    private func syncFromStore() {
        guard !didSync else { return }
        didSync = true
        if let s = store.songArtSettings {
            subject = SongArtSubjectMode(rawValue: s.subject) ?? .song
            countMode = SongArtCastCountMode(rawValue: s.count ?? "auto") ?? .auto
            selectedCast = s.cast ?? [:]
            favorites = Set(s.favorites)
        }
        if let active = store.currentSongArtDeck?.active {
            selectedDeckImageIDs = Array(active.imageIds.prefix(SongArtDeckResponse.maxLockedLooks))
            deckCharacterName = active.characterName
        }
    }

    private func saveAndDismiss() {
        haptic += 1
        isSaving = true
        Task {
            defer { isSaving = false }
            _ = await store.updateSongArtSettings(
                subject: subject.rawValue,
                cast: selectedCast,
                count: countMode.rawValue,
                favorites: Array(favorites).sorted()
            )
            dismiss()
        }
    }
}

// MARK: - L3 Global Default Drawing Parameters & Automation Rules Sheet

struct SongArtRulesSheet: View {
    @Bindable var store: YinqiStore
    var contextSong: Song? = nil

    @Environment(\.dismiss) private var dismiss

    @State private var subject: SongArtSubjectMode = .song
    @State private var countMode: SongArtCastCountMode = .auto
    @State private var styleMode: String = "auto" // auto | preset | limited | rotate
    @State private var styleFixed: String = "film"
    @State private var stylePool: Set<String> = []
    @State private var defaultOutfit: SongArtOutfitChip = .original
    @State private var drawCount: Int = 1
    @State private var storyMode: SongArtNarrativeMode = .auto
    @State private var storyScenes: Int = 6
    @State private var rules = SongArtRulesConfig()

    @State private var showCastSheet = false
    @State private var showPresetSheet = false
    @State private var dnaEnabled = true
    @State private var dnaSummary = ""
    @State private var dnaUserNote = ""
    @State private var dnaDirty = false
    @State private var isAnalyzingDNA = false
    @State private var isSaving = false
    @State private var didSync = false
    @State private var haptic = 0

    private var styleCatalog: [SongArtStyleChoice] {
        let remote = store.songArtSettings?.styleCatalog ?? []
        return remote.isEmpty ? SongArtStyleFamily.allDefaultCatalog : remote
    }

    private var castCatalog: SongArtCastCatalog {
        if let c = store.songArtSettings?.castCatalog, !c.allUnits.isEmpty {
            return c
        }
        return .fallbackDemo
    }

    private var currentCastSummary: String {
        let s = store.songArtSettings
        return castCatalog.summaryText(subject: subject.rawValue, cast: s?.cast, count: countMode.rawValue)
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Picker("选角模式", selection: $subject) {
                        ForEach(SongArtSubjectMode.allCases) { mode in
                            Text(mode.label).tag(mode)
                        }
                    }

                    if subject != .scenery {
                        Picker("出场人数", selection: $countMode) {
                            ForEach(SongArtCastCountMode.allCases) { mode in
                                Text(mode.label).tag(mode)
                            }
                        }
                    }

                    Button {
                        haptic += 1
                        showCastSheet = true
                    } label: {
                        HStack {
                            Text("角色阵容与收藏角色")
                                .foregroundStyle(YinqiTheme.primary)
                            Spacer()
                            Text(currentCastSummary)
                                .font(.subheadline)
                                .foregroundStyle(YinqiTheme.secondary)
                                .lineLimit(1)
                            Image(systemName: "chevron.right")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(YinqiTheme.tertiary)
                        }
                    }
                } header: {
                    Text("默认画谁")
                } footer: {
                    Text("单张曲绘与连续故事均严格沿用此处的人物与人数设定，不会随意抽陌生角色。")
                }

                Section {
                    Picker("画风策略", selection: $styleMode) {
                        Text("按歌挑").tag("auto")
                        Text("固定画风").tag("preset")
                        Text("轮换池").tag("limited")
                    }
                    .pickerStyle(.segmented)

                    if styleMode == "preset" || styleMode == "limited" || styleMode == "rotate" {
                        VStack(alignment: .leading, spacing: 12) {
                            ForEach(SongArtStyleFamily.grouped(from: styleCatalog), id: \.family.id) { group in
                                VStack(alignment: .leading, spacing: 6) {
                                    Text(group.family.title)
                                        .font(.caption.weight(.semibold))
                                        .foregroundStyle(YinqiTheme.tertiary)

                                    SongArtFlowLayout(horizontalSpacing: 8, verticalSpacing: 8) {
                                        ForEach(group.styles) { choice in
                                            let isSelected: Bool = (styleMode == "preset")
                                                ? (styleFixed == choice.key)
                                                : stylePool.contains(choice.key)
                                            Button {
                                                haptic += 1
                                                if styleMode == "preset" {
                                                    styleFixed = choice.key
                                                } else {
                                                    if stylePool.contains(choice.key) {
                                                        if stylePool.count > 1 { stylePool.remove(choice.key) }
                                                    } else {
                                                        stylePool.insert(choice.key)
                                                    }
                                                }
                                            } label: {
                                                Text(choice.label)
                                                    .font(.system(size: 12.5, weight: isSelected ? .semibold : .regular))
                                                    .foregroundStyle(isSelected ? YinqiTheme.primaryButtonFg : YinqiTheme.primary)
                                                    .padding(.horizontal, 11)
                                                    .padding(.vertical, 6)
                                                    .background(
                                                        isSelected ? YinqiTheme.amber : YinqiTheme.surfaceSubtle,
                                                        in: .capsule
                                                    )
                                            }
                                            .buttonStyle(.plain)
                                        }
                                    }
                                }
                            }
                        }
                        .padding(.vertical, 4)
                    }
                } header: {
                    Text(styleMode == "limited" || styleMode == "rotate" ? "默认画风（已选 \(stylePool.count) 款轮换）" : "默认画风")
                }

                Section {
                    Button {
                        haptic += 1
                        showPresetSheet = true
                    } label: {
                        HStack {
                            Text("画面参数与自由预设")
                                .foregroundStyle(YinqiTheme.primary)
                            Spacer()
                            Text(store.songArtVisualPresets?.summary ?? "默认自动")
                                .font(.subheadline)
                                .foregroundStyle(YinqiTheme.secondary)
                                .lineLimit(1)
                            Image(systemName: "chevron.right")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(YinqiTheme.tertiary)
                        }
                    }

                    Picker("默认每次张数", selection: $drawCount) {
                        ForEach([1, 2, 3, 4, 6], id: \.self) { n in
                            Text("\(n) 张").tag(n)
                        }
                    }
                    .pickerStyle(.segmented)

                    Picker("默认服装", selection: $defaultOutfit) {
                        ForEach(SongArtOutfitChip.allCases) { outfit in
                            Text(outfit.label).tag(outfit)
                        }
                    }

                    Picker("连续故事形态", selection: $storyMode) {
                        ForEach(SongArtNarrativeMode.allCases) { mode in
                            Text(mode.label).tag(mode)
                        }
                    }

                    Picker("连续故事默认幕数", selection: $storyScenes) {
                        Text("4 幕").tag(4)
                        Text("6 幕").tag(6)
                    }
                    .pickerStyle(.segmented)
                } header: {
                    Text("画面预设、服装与连续故事")
                }

                Section {
                    Toggle("生效中", isOn: $dnaEnabled)
                        .tint(YinqiTheme.toggleTrack)
                        .onChange(of: dnaEnabled) { _, _ in dnaDirty = true }

                    ZStack(alignment: .topLeading) {
                        if dnaSummary.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                            Text("光色、穿搭、鞋袜与互动偏好…")
                                .font(.subheadline)
                                .foregroundStyle(YinqiTheme.tertiary)
                                .padding(.top, 8)
                                .padding(.leading, 4)
                                .allowsHitTesting(false)
                        }
                        TextEditor(text: $dnaSummary)
                            .font(.subheadline)
                            .frame(minHeight: 84)
                            .scrollContentBackground(.hidden)
                            .onChange(of: dnaSummary) { _, _ in dnaDirty = true }
                    }

                    TextField("亲笔补充（最高优先，可空）", text: $dnaUserNote)
                        .font(.subheadline)
                        .onChange(of: dnaUserNote) { _, _ in dnaDirty = true }

                    Button {
                        haptic += 1
                        runAnalyzeDNA()
                    } label: {
                        HStack(spacing: 8) {
                            if isAnalyzingDNA {
                                ProgressView().controlSize(.small)
                            } else {
                                Image(systemName: "sparkles")
                                    .font(.subheadline.weight(.semibold))
                            }
                            Text(isAnalyzingDNA ? "正在看实图归纳…" : "看评分实图进化")
                                .font(.subheadline.weight(.semibold))
                        }
                        .foregroundStyle(YinqiTheme.amber)
                    }
                    .disabled(isAnalyzingDNA || isSaving)
                } header: {
                    Text("私人美学 DNA")
                } footer: {
                    let dna = store.songArtTasteDNA
                    let src = dna?.sourceLabel ?? "默认种子"
                    let seenPart = (dna?.sampleIds.isEmpty == false) ? " · 已看 \(dna?.sampleIds.count ?? 0) 张实图" : ""
                    let ratedPart = store.songArtTasteDNARatedCount > 0 ? " · 累计 \(store.songArtTasteDNARatedCount) 张反馈" : ""
                    Text("\(src)\(seenPart)\(ratedPart)")
                }

                Section("自动绘制规则") {
                    Toggle("收藏歌曲自动画", isOn: $rules.autoFavorites)
                        .tint(YinqiTheme.toggleTrack)

                    Toggle("播放每首都自动画", isOn: $rules.autoAll)
                        .tint(YinqiTheme.toggleTrack)

                    Stepper(value: $rules.autoAfter, in: 0...600, step: 5) {
                        HStack {
                            Text("听满后自动开画")
                            Spacer()
                            Text("\(rules.autoAfter) 秒")
                                .font(.system(.subheadline, design: .monospaced))
                                .foregroundStyle(YinqiTheme.secondary)
                        }
                    }

                    Toggle("跟着此刻天气与节日", isOn: $rules.moment)
                        .tint(YinqiTheme.toggleTrack)

                    Toggle("同专辑未画曲目共用画作", isOn: $rules.albumReuse)
                        .tint(YinqiTheme.toggleTrack)
                }
            }
            .navigationTitle("默认画图参数")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("取消") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(isSaving ? "保存中…" : "保存") {
                        saveAllDefaults()
                    }
                    .fontWeight(.semibold)
                    .disabled(isSaving)
                }
            }
        }
        .presentationDetents([.large])
        .presentationDragIndicator(.visible)
        .sheet(isPresented: $showCastSheet, onDismiss: {
            if let s = store.songArtSettings {
                subject = SongArtSubjectMode(rawValue: s.subject) ?? subject
                countMode = SongArtCastCountMode(rawValue: s.count ?? "auto") ?? countMode
            }
        }) {
            let targetSong = contextSong ?? store.player.current ?? Song(id: "", title: "默认设置", artist: "", album: "")
            SongArtCastPickerSheet(song: targetSong, store: store)
        }
        .sheet(isPresented: $showPresetSheet) {
            SongArtPresetSheet(store: store)
        }
        .task {
            async let sTask: Void = store.loadSongArtSettingsIfNeeded()
            async let dTask: Void = store.loadSongArtTasteDNA(force: true)
            async let pTask: Void = store.loadSongArtVisualPresets()
            _ = await (sTask, dTask, pTask)
            syncFromStore()
        }
        .sensoryFeedback(.impact(weight: .light), trigger: haptic)
    }

    private func syncFromStore() {
        guard !didSync else { return }
        didSync = true
        let s = store.songArtSettings
        subject = SongArtSubjectMode(rawValue: s?.subject ?? "song") ?? .song
        countMode = SongArtCastCountMode(rawValue: s?.count ?? "auto") ?? .auto
        let rawStyle = s?.style ?? "auto"
        styleMode = (rawStyle == "rotate") ? "limited" : rawStyle
        styleFixed = (s?.styleFixed.isEmpty == false) ? (s?.styleFixed ?? "film") : "film"
        let pool = s?.stylePool ?? []
        stylePool = pool.isEmpty ? Set(["film", "bonnard", "pencil", "cel90s"]) : Set(pool)
        defaultOutfit = SongArtOutfitChip(rawValue: s?.defaultOutfit ?? "original") ?? .original
        let rawDrawCount = s?.drawCount ?? 1
        drawCount = [1, 2, 3, 4, 6].contains(rawDrawCount) ? rawDrawCount : max(1, min(6, rawDrawCount))
        storyMode = SongArtNarrativeMode(rawValue: s?.storyMode ?? "auto") ?? .auto
        storyScenes = (s?.storyScenes == 4) ? 4 : 6
        rules = SongArtRulesConfig(from: s)
        let dna = store.songArtTasteDNA ?? .seedDefault
        dnaEnabled = dna.enabled
        dnaSummary = dna.summary
        dnaUserNote = dna.userNote
        dnaDirty = false
    }

    private func runAnalyzeDNA() {
        guard !isAnalyzingDNA else { return }
        isAnalyzingDNA = true
        Task {
            defer { isAnalyzingDNA = false }
            let ok = await store.analyzeSongArtTasteDNA()
            if ok, let dna = store.songArtTasteDNA {
                dnaEnabled = dna.enabled
                dnaSummary = dna.summary
                dnaUserNote = dna.userNote
                dnaDirty = false
            }
        }
    }

    private func saveAllDefaults() {
        haptic += 1
        isSaving = true
        let resolvedStyleMode = (styleMode == "limited" && stylePool.isEmpty) ? "rotate" : styleMode
        let resolvedPool = stylePool.isEmpty ? nil : Array(stylePool).sorted()
        let keepCast: [String: [String]?]? = (subject == .cast || subject == .mix) ? store.songArtSettings?.cast : nil
        let shouldSaveDNA = dnaDirty
        let nextDNAEnabled = dnaEnabled
        let nextDNASummary = dnaSummary
        let nextDNAUserNote = dnaUserNote
        Task {
            defer { isSaving = false }
            let ok = await store.updateSongArtSettings(
                subject: subject.rawValue,
                style: resolvedStyleMode,
                styleFixed: styleFixed,
                stylePool: resolvedPool,
                cast: keepCast,
                count: countMode.rawValue,
                drawCount: drawCount,
                defaultOutfit: defaultOutfit.rawValue,
                storyMode: storyMode.rawValue,
                storyScenes: storyScenes,
                rules: rules,
                toastMessage: "已保存默认画图参数"
            )
            if shouldSaveDNA {
                _ = await store.saveSongArtTasteDNA(
                    enabled: nextDNAEnabled,
                    summary: nextDNASummary,
                    userNote: nextDNAUserNote,
                    toastMessage: nil
                )
            }
            if ok { dismiss() }
        }
    }
}

// MARK: - L3 Album Art Style Prefs & Batch Fill Sheet

struct SongArtAlbumPrefsSheet: View {
    let albumID: String
    let albumName: String
    let artistName: String
    let songs: [Song]
    @Bindable var store: YinqiStore

    @Environment(\.dismiss) private var dismiss
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    @State private var selectedStyleKey = "" // "" = follow global
    @State private var isSaving = false
    @State private var isFilling = false
    @State private var fillResultMessage: String?
    @State private var haptic = 0

    private var styleCatalog: [SongArtStyleChoice] {
        let remote = store.songArtSettings?.styleCatalog ?? []
        return remote.isEmpty ? SongArtStyleFamily.allDefaultCatalog : remote
    }

    private var motionAnim: Animation {
        reduceMotion ? .easeOut(duration: 0.14) : .snappy(duration: 0.20, extraBounce: 0)
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    HStack(spacing: 8) {
                        Text(albumName)
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(YinqiTheme.primary)
                            .lineLimit(1)
                        Spacer()
                        Text("\(songs.count) 首")
                            .font(.system(size: 12.5, design: .monospaced))
                            .foregroundStyle(YinqiTheme.secondary)
                    }

                    // Follow Global Option
                    VStack(alignment: .leading, spacing: 8) {
                        Text("本专画风")
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(YinqiTheme.secondary)

                        styleChoiceButton(key: "", label: "跟随全局设置")
                    }

                    // 4 Families × 19 Styles via FlowLayout (no horizontal scroll wall)
                    ForEach(SongArtStyleFamily.grouped(from: styleCatalog), id: \.family.id) { group in
                        VStack(alignment: .leading, spacing: 8) {
                            Text(group.family.title)
                                .font(.system(size: 11.5, weight: .semibold))
                                .foregroundStyle(YinqiTheme.tertiary)

                            SongArtFlowLayout(horizontalSpacing: 12, verticalSpacing: 8) {
                                ForEach(group.styles) { choice in
                                    styleChoiceButton(key: choice.key, label: choice.label)
                                }
                            }
                        }
                    }

                    if let msg = fillResultMessage, !msg.isEmpty {
                        Text(msg)
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(YinqiTheme.amber)
                    }

                    VStack(spacing: 10) {
                        Button {
                            savePrefs()
                        } label: {
                            HStack(spacing: 6) {
                                if isSaving {
                                    ProgressView()
                                        .controlSize(.small)
                                        .tint(YinqiTheme.primaryButtonFg)
                                }
                                Text(isSaving ? "保存中…" : "保存本专画风")
                                    .font(.system(size: 15, weight: .semibold))
                            }
                            .foregroundStyle(YinqiTheme.primaryButtonFg)
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 13)
                            .background(YinqiTheme.amber, in: .capsule)
                        }
                        .buttonStyle(.plain)
                        .disabled(isSaving || isFilling)

                        Button {
                            triggerAlbumFill()
                        } label: {
                            HStack(spacing: 6) {
                                if isFilling {
                                    ProgressView().controlSize(.small)
                                }
                                Text(isFilling ? "排队中…" : "补画本专未画曲目")
                                    .font(.system(size: 14, weight: .medium))
                            }
                            .foregroundStyle(YinqiTheme.primary)
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 11)
                            .background(YinqiTheme.surfaceSubtle, in: .capsule)
                        }
                        .buttonStyle(.plain)
                        .disabled(isFilling || songs.isEmpty)
                    }
                    .padding(.top, 6)
                }
                .padding(.horizontal, 18)
                .padding(.vertical, 14)
            }
            .scrollIndicators(.hidden)
            .navigationTitle("本专画风")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("关闭") { dismiss() }
                }
            }
        }
        .presentationDetents([.large])
        .presentationDragIndicator(.visible)
        .task {
            await store.loadSongArtSettingsIfNeeded()
            if let prefs = await store.loadAlbumArtPrefs(albumID: albumID) {
                selectedStyleKey = prefs.styleKey
            }
        }
        .sensoryFeedback(.impact(weight: .light), trigger: haptic)
    }

    private func styleChoiceButton(key: String, label: String) -> some View {
        let selected = selectedStyleKey == key
        return Button {
            haptic += 1
            withAnimation(motionAnim) {
                selectedStyleKey = key
            }
        } label: {
            VStack(spacing: 3) {
                Text(label)
                    .font(.system(size: 13.5, weight: selected ? .semibold : .regular))
                    .foregroundStyle(selected ? YinqiTheme.primary : YinqiTheme.secondary)
                Capsule()
                    .fill(selected ? YinqiTheme.amber : Color.clear)
                    .frame(width: 18, height: 2)
            }
        }
        .buttonStyle(.plain)
    }

    private func savePrefs() {
        haptic += 1
        isSaving = true
        let keyToSave: String? = selectedStyleKey.isEmpty ? nil : selectedStyleKey
        Task {
            defer { isSaving = false }
            let saved = await store.saveAlbumArtPrefs(
                albumID: albumID,
                albumName: albumName,
                artistName: artistName,
                styleKey: keyToSave
            )
            if saved != nil {
                dismiss()
            }
        }
    }

    private func triggerAlbumFill() {
        haptic += 1
        isFilling = true
        Task {
            defer { isFilling = false }
            if let res = await store.fillAlbumArt(
                albumID: albumID,
                albumName: albumName,
                artistName: artistName,
                songs: songs,
                styleKey: selectedStyleKey
            ) {
                fillResultMessage = res.toastSummary
            }
        }
    }
}
