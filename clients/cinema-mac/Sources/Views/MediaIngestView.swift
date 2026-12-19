import SwiftUI

enum MediaPackFilter: String, CaseIterable, Identifiable {
    case all = "全部"
    case packOnly = "仅合集"
    case singleOnly = "仅单集"
    var id: String { rawValue }
}

/// 纯前端候选片源分区筛选器（对照 animeko BtListPresentation：将结果无损拆分为 included + excluded，零后端改动）。
struct CinemaMediaCandidateFilter: Equatable {
    var hideDeadSeeds: Bool = true
    var zhSubOnly: Bool = false
    var packFilter: MediaPackFilter = .all
    var resolution: String = ""

    static func availableResolutions(in candidates: [CinemaMediaCandidate]) -> [String] {
        var seen = Set<String>()
        var out: [String] = []
        for c in candidates {
            if let r = c.specs?.resolution?.trimmingCharacters(in: .whitespacesAndNewlines), !r.isEmpty {
                let key = r.uppercased()
                if !seen.contains(key) {
                    seen.insert(key)
                    out.append(r)
                }
            }
        }
        return out
    }

    func partition(_ candidates: [CinemaMediaCandidate]) -> (included: [CinemaMediaCandidate], excluded: [CinemaMediaCandidate]) {
        var inc: [CinemaMediaCandidate] = []
        var exc: [CinemaMediaCandidate] = []
        for c in candidates {
            if matches(c) {
                inc.append(c)
            } else {
                exc.append(c)
            }
        }
        return (inc, exc)
    }

    private func matches(_ c: CinemaMediaCandidate) -> Bool {
        let sp = c.specs
        if hideDeadSeeds && sp?.deadSeed == true { return false }
        if zhSubOnly && sp?.hasZhSub != true { return false }
        switch packFilter {
        case .all: break
        case .packOnly: if sp?.pack != true { return false }
        case .singleOnly: if sp?.pack == true { return false }
        }
        if !resolution.isEmpty {
            guard let r = sp?.resolution, r.caseInsensitiveCompare(resolution) == .orderedSame else {
                return false
            }
        }
        return true
    }
}

/// 找片与入库（对齐原版 `cinema-view.js` 与 `cinema-job-status.js` + animeko 候选多维筛选与死种折叠）：
/// - 停留期间每 8 秒自动轮询任务与 115 离线队列；
/// - 严格按 `refresh.details` 核实入库状态；
/// - 纯前端动态筛选（分辨率 / 仅中字 / 合集单集 / 过滤死种）与可展开低匹配区；
/// - 支持 `retryId` 失败步骤定向重试与按 `embyType`/`episode` 精准直达播放或详情。
enum MediaCandidateSort: String, CaseIterable, Identifiable {
    case recommended = "推荐排序"
    case seeders = "做种优先"
    case size = "体积优先"
    var id: String { rawValue }
}

struct MediaIngestView: View {
    @Environment(CinemaStore.self) private var store
    @State private var inputText = ""
    @State private var candFilter = CinemaMediaCandidateFilter()
    @State private var candSort: MediaCandidateSort = .recommended
    @State private var submittedPicks: Set<Int> = []
    @State private var failedPicks: Set<Int> = []
    @State private var showExcludedCandidates = false
    @FocusState private var searchFocused: Bool

    private func parseSizeGB(_ raw: String?) -> Double {
        guard let raw else { return 0 }
        let s = raw.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        let numStr = s.prefix { $0.isNumber || $0 == "." }
        guard let val = Double(numStr) else { return 0 }
        if s.contains("TB") || s.contains("T") { return val * 1024 }
        if s.contains("MB") || s.contains("M") { return val / 1024 }
        return val
    }

    private func sortedCandidates(_ items: [CinemaMediaCandidate]) -> [CinemaMediaCandidate] {
        switch candSort {
        case .recommended:
            return items
        case .seeders:
            return items.enumerated().sorted { lhs, rhs in
                let a = lhs.element.specs?.seeders ?? -1
                let b = rhs.element.specs?.seeders ?? -1
                return a != b ? a > b : lhs.offset < rhs.offset
            }.map(\.element)
        case .size:
            return items.enumerated().sorted { lhs, rhs in
                let a = parseSizeGB(lhs.element.size)
                let b = parseSizeGB(rhs.element.size)
                return abs(a - b) > 0.01 ? a > b : lhs.offset < rhs.offset
            }.map(\.element)
        }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 26) {
                // 标题与动作条
                HStack(alignment: .firstTextBaseline) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("找片与入库")
                            .font(.system(size: 28, weight: .bold))
                            .tracking(-0.6)
                            .foregroundStyle(CinemaTheme.primary)
                        Text("输入片名搜源，或直接粘贴磁力链接、InfoHash、115 分享链（含提取码）、作品资料链接")
                            .font(.system(size: 12.5))
                            .foregroundStyle(CinemaTheme.secondary)
                    }
                    Spacer()
                    HStack(spacing: 8) {
                        Button {
                            Task { await store.loadMediaJobs(refresh: true) }
                        } label: {
                            Label("刷新任务", systemImage: "arrow.clockwise")
                                .font(.system(size: 12.5, weight: .medium))
                                .foregroundStyle(CinemaTheme.primary)
                                .padding(.horizontal, 14)
                                .frame(height: 32)
                                .cinemaNavGlassCapsule(interactive: true)
                        }
                        .buttonStyle(.plain)
                        .disabled(store.isLoadingJobs)

                        Button {
                            Task { await store.triggerIngest(refreshOnly: false) }
                        } label: {
                            HStack(spacing: 6) {
                                if store.isRunningIngest {
                                    ProgressView().controlSize(.mini)
                                } else {
                                    Image(systemName: "wand.and.stars")
                                }
                                Text(store.isRunningIngest ? "正在整理…" : "整理并刷新片库")
                            }
                            .font(.system(size: 12.5, weight: .semibold))
                            .foregroundStyle(Color.black.opacity(0.92))
                            .padding(.horizontal, 16)
                            .frame(height: 32)
                            .background(CinemaTheme.primary, in: Capsule())
                        }
                        .buttonStyle(.plain)
                        .disabled(store.isRunningIngest)
                    }
                }

                // 搜片 / 链接解析输入条
                HStack(spacing: 10) {
                    Image(systemName: CinemaStore.isDirectMediaLink(inputText) ? "link" : "magnifyingglass")
                        .foregroundStyle(CinemaStore.isDirectMediaLink(inputText) ? CinemaTheme.amberGlow : CinemaTheme.tertiary)
                    TextField("片名 / magnet:?xt=... / 115 分享链接 / 作品链接 / 裸 Hash", text: $inputText)
                        .textFieldStyle(.plain)
                        .font(.system(size: 14))
                        .focused($searchFocused)
                        .onSubmit {
                            Task { await store.searchOrResolveMedia(inputText) }
                        }
                    if !inputText.isEmpty {
                        Button {
                            inputText = ""
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(CinemaTheme.tertiary)
                        }
                        .buttonStyle(.plain)
                    }
                    Button {
                        Task { await store.searchOrResolveMedia(inputText) }
                    } label: {
                        Text(store.isSearchingSources ? "检索中…" : (CinemaStore.isDirectMediaLink(inputText) ? "解析链接" : "全网找片"))
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(Color.black.opacity(0.92))
                            .padding(.horizontal, 18)
                            .frame(height: 34)
                            .background(CinemaTheme.primary, in: Capsule())
                    }
                    .buttonStyle(.plain)
                    .disabled(store.isSearchingSources || inputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
                .padding(.horizontal, 16)
                .padding(.vertical, 10)
                .background(CinemaTheme.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 14, style: .continuous)
                        .strokeBorder(CinemaTheme.hairline, lineWidth: 1)
                )

                // 状态回执横幅（含失败定向重试）
                if let banner = store.ingestStatusBanner, !banner.isEmpty {
                    HStack(spacing: 10) {
                        Image(systemName: store.ingestBannerIsError ? "exclamationmark.circle.fill" : "checkmark.circle.fill")
                            .foregroundStyle(store.ingestBannerIsError ? CinemaTheme.danger : CinemaTheme.emerald)
                        Text(banner)
                            .font(.system(size: 13))
                            .foregroundStyle(CinemaTheme.primary)
                        Spacer()
                        if let rid = store.pendingRetryID {
                            Button("重试此步") {
                                Task { await store.triggerIngest(retryID: rid) }
                            }
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(CinemaTheme.amberGlow)
                            .buttonStyle(.plain)
                        } else if let rk = store.pendingRetryKind, !rk.isEmpty {
                            Button("重试刷新") {
                                Task { await store.triggerIngest(retryKind: rk) }
                            }
                            .font(.system(size: 12, weight: .semibold))
                            .foregroundStyle(CinemaTheme.amberGlow)
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 10)
                    .background(
                        (store.ingestBannerIsError ? CinemaTheme.danger : CinemaTheme.emerald).opacity(0.12),
                        in: RoundedRectangle(cornerRadius: 10, style: .continuous)
                    )
                }

                // 候选片源列表（含空态提示）
                if store.isSearchingSources {
                    HStack {
                        Spacer()
                        ProgressView("正在全网检索候选片源…").padding(.vertical, 36)
                        Spacer()
                    }
                } else if let sources = store.mediaSources {
                    VStack(alignment: .leading, spacing: 12) {
                        HStack {
                            Text("候选片源 · \(sources.query)（\(sources.candidates.count)）")
                                .font(.system(size: 15, weight: .semibold))
                                .foregroundStyle(CinemaTheme.primary)
                            Spacer()
                            if !sources.tradeoffHint.isEmpty {
                                Text(sources.tradeoffHint)
                                    .font(.system(size: 12))
                                    .foregroundStyle(CinemaTheme.secondary)
                            }
                        }

                        if sources.candidates.isEmpty {
                            VStack(alignment: .leading, spacing: 6) {
                                Text(sources.hint.isEmpty ? "没有找到匹配的可用候选片源。" : sources.hint)
                                    .font(.system(size: 13))
                                    .foregroundStyle(CinemaTheme.secondary)
                                Text("可以换个常用别名/英文原名再搜，或直接粘贴磁力 / 115 分享链接。")
                                    .font(.system(size: 12))
                                    .foregroundStyle(CinemaTheme.tertiary)
                            }
                            .padding(.vertical, 12)
                        } else {
                            let resolutions = CinemaMediaCandidateFilter.availableResolutions(in: sources.candidates)
                            let rawPart = candFilter.partition(sources.candidates)
                            let part = (included: sortedCandidates(rawPart.included), excluded: rawPart.excluded)

                            // 语义分区筛选条：排序下拉 + 开关芯片 + 合集/分辨率微选（告别 10+ 颗一模一样白灰胶囊）
                            HStack(spacing: 8) {
                                CinemaPopupMenu {
                                    MediaCandidateSort.allCases.map { s in
                                        CinemaMenuEntry.item(title: s.rawValue, checked: candSort == s) {
                                            candSort = s
                                        }
                                    }
                                } label: {
                                    CinemaDropdownLabel(text: candSort.rawValue, active: candSort != .recommended, icon: "arrow.up.arrow.down")
                                }

                                Rectangle()
                                    .fill(CinemaTheme.hairline)
                                    .frame(width: 1, height: 16)
                                    .padding(.horizontal, 2)

                                toggleChip("过滤死种", icon: "bolt.slash", active: candFilter.hideDeadSeeds) {
                                    candFilter.hideDeadSeeds.toggle()
                                }
                                toggleChip("仅中字", icon: "captions.bubble", active: candFilter.zhSubOnly) {
                                    candFilter.zhSubOnly.toggle()
                                }

                                CinemaPopupMenu {
                                    MediaPackFilter.allCases.map { pf in
                                        CinemaMenuEntry.item(title: pf.rawValue, checked: candFilter.packFilter == pf) {
                                            candFilter.packFilter = pf
                                        }
                                    }
                                } label: {
                                    CinemaDropdownLabel(
                                        text: candFilter.packFilter == .all ? "分集范围" : candFilter.packFilter.rawValue,
                                        active: candFilter.packFilter != .all
                                    )
                                }

                                if !resolutions.isEmpty {
                                    CinemaPopupMenu {
                                        var entries: [CinemaMenuEntry] = [
                                            .item(title: "全部画质", checked: candFilter.resolution.isEmpty) { candFilter.resolution = "" },
                                            .divider,
                                        ]
                                        entries += resolutions.map { res in
                                            CinemaMenuEntry.item(
                                                title: res,
                                                checked: candFilter.resolution.caseInsensitiveCompare(res) == .orderedSame
                                            ) {
                                                candFilter.resolution = res
                                            }
                                        }
                                        return entries
                                    } label: {
                                        CinemaDropdownLabel(
                                            text: candFilter.resolution.isEmpty ? "画质" : candFilter.resolution,
                                            active: !candFilter.resolution.isEmpty
                                        )
                                    }
                                }

                                Spacer()

                                Text("\(part.included.count) / \(sources.candidates.count)")
                                    .font(.system(size: 11.5, design: .monospaced))
                                    .foregroundStyle(CinemaTheme.tertiary)
                            }

                            if part.included.isEmpty {
                                HStack(spacing: 10) {
                                    Text("当前筛选条件排除了全部 \(sources.candidates.count) 条候选。")
                                        .font(.system(size: 13))
                                        .foregroundStyle(CinemaTheme.secondary)
                                    Button("恢复全部") {
                                        candFilter = CinemaMediaCandidateFilter(hideDeadSeeds: false)
                                    }
                                    .font(.system(size: 12, weight: .semibold))
                                    .foregroundStyle(CinemaTheme.amberGlow)
                                    .buttonStyle(.plain)
                                }
                                .padding(.vertical, 12)
                            } else {
                                VStack(spacing: 0) {
                                    ForEach(part.included) { cand in
                                        candidateRow(cand, query: sources.query)
                                        if cand.id != part.included.last?.id {
                                            Divider().overlay(CinemaTheme.hairline)
                                        }
                                    }
                                }
                            }

                            if !part.excluded.isEmpty {
                                VStack(alignment: .leading, spacing: 6) {
                                    Button {
                                        withAnimation(.snappy(duration: 0.2)) {
                                            showExcludedCandidates.toggle()
                                        }
                                    } label: {
                                        HStack(spacing: 6) {
                                            Image(systemName: showExcludedCandidates ? "chevron.down" : "chevron.right")
                                                .font(.system(size: 10, weight: .semibold))
                                            Text(showExcludedCandidates
                                                 ? "收起已过滤的 \(part.excluded.count) 条低匹配 / 死种候选"
                                                 : "展开其余 \(part.excluded.count) 条低匹配 / 死种候选")
                                                .font(.system(size: 12, weight: .medium))
                                        }
                                        .foregroundStyle(CinemaTheme.tertiary)
                                        .padding(.top, 6)
                                    }
                                    .buttonStyle(.plain)

                                    if showExcludedCandidates {
                                        VStack(spacing: 0) {
                                            ForEach(part.excluded) { cand in
                                                candidateRow(cand, query: sources.query)
                                                    .opacity(0.68)
                                                if cand.id != part.excluded.last?.id {
                                                    Divider().overlay(CinemaTheme.hairline)
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }

                // 最近入库任务 & 115 离线任务（窄窗/开虹夏抽屉时自动转为纵向堆叠，不压扁任务列）
                if let jobsRes = store.mediaJobs {
                    ViewThatFits(in: .horizontal) {
                        HStack(alignment: .top, spacing: 28) {
                            jobsSection(jobsRes)
                                .frame(minWidth: 420, maxWidth: .infinity, alignment: .leading)
                            offlineSection(jobsRes)
                                .frame(width: 320, alignment: .leading)
                        }
                        VStack(alignment: .leading, spacing: 24) {
                            jobsSection(jobsRes)
                                .frame(maxWidth: .infinity, alignment: .leading)
                            offlineSection(jobsRes)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                }
            }
            .padding(.horizontal, CinemaTheme.gutter)
            .padding(.top, 26)
            .padding(.bottom, 64)
        }
        .safeAreaInset(edge: .top, spacing: 0) {
            Color.clear.frame(height: 56)
        }
        .ignoresSafeArea(edges: .top)
        .overlay(alignment: .top) {
            LinearGradient(
                stops: [
                    .init(color: CinemaTheme.canvas.opacity(0.95), location: 0.0),
                    .init(color: CinemaTheme.canvas.opacity(0.80), location: 0.62),
                    .init(color: CinemaTheme.canvas.opacity(0.0), location: 1.0),
                ],
                startPoint: .top,
                endPoint: .bottom
            )
            .frame(height: 82)
            .ignoresSafeArea(edges: .top)
            .allowsHitTesting(false)
        }
        .background(CinemaTheme.canvas)
        .onAppear {
            if inputText.isEmpty && !store.ingestQuery.isEmpty {
                inputText = store.ingestQuery
            }
        }
        .onChange(of: store.ingestQuery) { _, newVal in
            if !newVal.isEmpty && inputText != newVal {
                inputText = newVal
            }
        }
        .onChange(of: store.mediaSources?.query) { _, _ in
            candFilter = CinemaMediaCandidateFilter()
            candSort = .recommended
            submittedPicks = []
            failedPicks = []
            showExcludedCandidates = false
        }
        .onChange(of: store.searchFocusRequest) { _, _ in
            if store.activeSection == .ingest && store.detailStack.isEmpty && store.discovery.selected == nil {
                searchFocused = true
            }
        }
        // 停留该页期间每 8 秒轮询任务，每 3 轮（24 秒）顺带核对一次 115 离线队列进度
        .task {
            var tick = 0
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(8))
                guard !Task.isCancelled else { break }
                if store.activeSection == .ingest && !store.isRunningIngest && !store.isLoadingJobs {
                    tick += 1
                    await store.loadMediaJobs(refresh: tick % 3 == 0, silent: true)
                }
            }
        }
    }

    private func jobsSection(_ jobsRes: CinemaMediaJobsResponse) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                Text("近期点播与入库任务（\(jobsRes.jobs.count)）")
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(CinemaTheme.primary)
                Text("· 每 8 秒自动核对")
                    .font(.system(size: 11.5))
                    .foregroundStyle(CinemaTheme.tertiary)
            }

            if jobsRes.jobs.isEmpty {
                Text("暂无点播任务记录。")
                    .font(.system(size: 13))
                    .foregroundStyle(CinemaTheme.secondary)
                    .padding(.vertical, 12)
            } else {
                VStack(spacing: 0) {
                    ForEach(jobsRes.jobs) { job in
                        jobRow(job, refresh: jobsRes.refresh)
                        if job.id != jobsRes.jobs.last?.id {
                            Divider().overlay(CinemaTheme.hairline)
                        }
                    }
                }
            }
        }
    }

    private func offlineSection(_ jobsRes: CinemaMediaJobsResponse) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("115 离线队列（\(jobsRes.offlineTasks.count)）")
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(CinemaTheme.primary)

            if !jobsRes.offlineError.isEmpty {
                Text(jobsRes.offlineError)
                    .font(.system(size: 12.5))
                    .foregroundStyle(CinemaTheme.danger)
            } else if jobsRes.offlineTasks.isEmpty {
                Text("点刷新可核对 115 离线下载。")
                    .font(.system(size: 13))
                    .foregroundStyle(CinemaTheme.secondary)
                    .padding(.vertical, 12)
            } else {
                VStack(spacing: 0) {
                    ForEach(jobsRes.offlineTasks) { task in
                        offlineRow(task)
                        if task.id != jobsRes.offlineTasks.last?.id {
                            Divider().overlay(CinemaTheme.hairline)
                        }
                    }
                }
            }
        }
    }

    private func toggleChip(_ title: String, icon: String, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 5) {
                Image(systemName: icon)
                    .font(.system(size: 10.5, weight: .semibold))
                Text(verbatim: title)
                    .font(.system(size: 12, weight: active ? .semibold : .medium))
            }
            .foregroundStyle(active ? Color.black.opacity(0.92) : CinemaTheme.secondary)
            .padding(.horizontal, 11)
            .frame(height: 30)
            .background(active ? CinemaTheme.primary : Color.white.opacity(0.07), in: Capsule())
            .overlay(Capsule().strokeBorder(active ? Color.clear : CinemaTheme.hairline, lineWidth: 0.6))
            .contentShape(Capsule())
        }
        .buttonStyle(CinemaTactileButtonStyle())
    }

    private func candidateRow(_ cand: CinemaMediaCandidate, query: String) -> some View {
        let isSubmittingThis = (store.savingPick == cand.pick)
        let metaLine: String = {
            var parts: [String] = []
            if let sp = cand.specs {
                parts.append(contentsOf: sp.badges.prefix(4))
                if sp.hasZhSub == true && !parts.contains(where: { $0.contains("中") }) {
                    parts.append("中字")
                }
                if sp.pack == true { parts.append("合集") }
            }
            if let ch = cand.channel, !ch.isEmpty { parts.append(ch) }
            return parts.joined(separator: " · ")
        }()

        return HStack(alignment: .center, spacing: 16) {
            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 7) {
                    if cand.recommended {
                        Text("推荐")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(Color.black.opacity(0.92))
                            .padding(.horizontal, 6.5)
                            .padding(.vertical, 2)
                            .background(CinemaTheme.primary, in: Capsule())
                    }
                    Text(cand.title)
                        .font(.system(size: 13.5, weight: .medium))
                        .foregroundStyle(CinemaTheme.primary)
                        .lineLimit(2)
                }

                if !metaLine.isEmpty {
                    Text(metaLine)
                        .font(.system(size: 11.5, design: .monospaced))
                        .foregroundStyle(CinemaTheme.secondary)
                        .lineLimit(1)
                }

                if let note = cand.specs?.compatNote, !note.isEmpty {
                    Text(note)
                        .font(.system(size: 11.5))
                        .foregroundStyle(CinemaTheme.amberGlow)
                }
            }

            Spacer(minLength: 10)

            // 右对齐等宽数据列（体积 / 做种 / 日期）
            VStack(alignment: .trailing, spacing: 3) {
                if let size = cand.size, !size.isEmpty {
                    Text(size)
                        .font(.system(size: 12, weight: .medium, design: .monospaced))
                        .foregroundStyle(CinemaTheme.primary.opacity(0.88))
                }
                HStack(spacing: 8) {
                    if let seeders = cand.specs?.seeders {
                        Text("做种 \(seeders)")
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(cand.specs?.deadSeed == true ? CinemaTheme.danger : CinemaTheme.tertiary)
                    }
                    if let date = cand.date, !date.isEmpty {
                        Text(date)
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(CinemaTheme.tertiary)
                    }
                }
            }
            .frame(minWidth: 110, alignment: .trailing)

            let alreadySubmitted = submittedPicks.contains(cand.pick)
            let didFail = failedPicks.contains(cand.pick)
            Button {
                failedPicks.remove(cand.pick)
                submittedPicks.insert(cand.pick)
                Task {
                    let ok = await store.saveMediaCandidate(title: query, pick: cand.pick)
                    if !ok {
                        submittedPicks.remove(cand.pick)
                        failedPicks.insert(cand.pick)
                    }
                }
            } label: {
                HStack(spacing: 5) {
                    if isSubmittingThis {
                        ProgressView().controlSize(.mini)
                    } else if alreadySubmitted {
                        Image(systemName: "checkmark").font(.system(size: 11, weight: .bold))
                    } else if didFail {
                        Image(systemName: "arrow.clockwise").font(.system(size: 11, weight: .bold))
                    }
                    Text(isSubmittingThis ? "提交中…" : (alreadySubmitted ? "已提交" : (didFail ? "重试" : "入库")))
                }
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(alreadySubmitted || didFail ? .white : Color.black.opacity(0.92))
                .padding(.horizontal, 14)
                .frame(height: 30)
                .background(
                    alreadySubmitted
                        ? CinemaTheme.emerald.opacity(0.75)
                        : (didFail
                            ? CinemaTheme.danger.opacity(0.88)
                            : (store.savingPick == nil ? CinemaTheme.primary : CinemaTheme.primary.opacity(0.35))),
                    in: Capsule()
                )
            }
            .buttonStyle(CinemaTactileButtonStyle())
            .disabled(store.savingPick != nil || alreadySubmitted)
        }
        .padding(.vertical, 12)
    }

    private func jobRow(_ job: CinemaMediaJob, refresh: CinemaMediaJobsRefresh?) -> some View {
        let verified = CinemaJobStatusFormatter.label(for: job, refresh: refresh)
        return HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 8) {
                    Text(job.title)
                        .font(.system(size: 13.5, weight: .medium))
                        .foregroundStyle(CinemaTheme.primary)
                        .lineLimit(1)
                    if let created = job.createdAt, !created.isEmpty {
                        Text(String(created.prefix(16)).replacingOccurrences(of: "T", with: " "))
                            .font(.system(size: 10.5, design: .monospaced))
                            .foregroundStyle(CinemaTheme.tertiary)
                    }
                }
                if let msg = job.message, !msg.isEmpty {
                    Text(msg)
                        .font(.system(size: 12))
                        .foregroundStyle(CinemaTheme.secondary)
                        .lineLimit(2)
                }
            }
            Spacer()
            Text(verified.text)
                .font(.system(size: 11.5, weight: .medium))
                .foregroundStyle(
                    job.status == "failed"
                        ? CinemaTheme.danger
                        : (verified.verifiedInLibrary ? CinemaTheme.emerald : CinemaTheme.amberGlow)
                )
            if ["waiting", "queued"].contains(job.status) {
                Button("停止查找") { Task { await store.stopDiscovery(job) } }
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(CinemaTheme.secondary)
                    .padding(.horizontal, 11)
                    .frame(height: 26)
                    .cinemaNavGlassCapsule(interactive: true)
                    .buttonStyle(CinemaTactileButtonStyle())
            }
            if let eid = job.embyId, !eid.isEmpty {
                let isSeries = (job.embyType == "Series")
                let btnLabel: String = {
                    if isSeries { return "打开剧集" }
                    if let ep = job.episode { return "播放第 \(ep) 集" }
                    return "播放"
                }()
                Button(btnLabel) {
                    if isSeries {
                        store.openDetail(itemID: eid)
                    } else {
                        Task { await store.playItem(id: eid) }
                    }
                }
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(.white)
                .padding(.horizontal, 12)
                .frame(height: 26)
                .background(CinemaTheme.amber, in: Capsule())
                .buttonStyle(.plain)
            }
        }
        .padding(.vertical, 10)
    }

    private func offlineRow(_ task: CinemaOfflineTask) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(task.name)
                .font(.system(size: 12.5, weight: .medium))
                .foregroundStyle(CinemaTheme.primary)
                .lineLimit(1)
            HStack(spacing: 8) {
                Text(task.status).font(.system(size: 11.5)).foregroundStyle(CinemaTheme.secondary)
                if let pct = task.percent {
                    Text(String(format: "%.0f%%", pct))
                        .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(CinemaTheme.amberGlow)
                }
                if let size = task.size {
                    Text(size).font(.system(size: 11.5, design: .monospaced)).foregroundStyle(CinemaTheme.tertiary)
                }
            }
            if let pct = task.percent, pct > 0 && pct < 100 {
                CinemaProgressBar(percent: pct, height: 3)
            }
        }
        .padding(.vertical, 9)
    }
}
