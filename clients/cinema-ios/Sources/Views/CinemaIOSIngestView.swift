import SwiftUI

enum CinemaIOSIngestSort: String, CaseIterable, Identifiable {
    case recommended = "推荐排序"
    case seeders = "做种优先"
    case size = "体积优先"
    var id: String { rawValue }
}

struct CinemaIOSIngestView: View {
    @Environment(CinemaStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    @State private var inputText = ""
    @State private var submittedPicks: Set<Int> = []
    @State private var failedPicks: Set<Int> = []
    @State private var zhSubOnly = false
    @State private var hideDeadSeeds = true
    @State private var sortMode: CinemaIOSIngestSort = .recommended
    @State private var openDetailID: String?

    private func parseSizeGB(_ raw: String?) -> Double {
        guard let raw else { return 0 }
        let s = raw.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        let numStr = s.prefix { $0.isNumber || $0 == "." }
        guard let val = Double(numStr) else { return 0 }
        if s.contains("TB") || s.contains("T") { return val * 1024 }
        if s.contains("MB") || s.contains("M") { return val / 1024 }
        return val
    }

    private func filteredAndSorted(_ items: [CinemaMediaCandidate]) -> [CinemaMediaCandidate] {
        let filtered = items.filter { c in
            if hideDeadSeeds && c.specs?.deadSeed == true { return false }
            if zhSubOnly && c.specs?.hasZhSub != true { return false }
            return true
        }
        switch sortMode {
        case .recommended:
            return filtered
        case .seeders:
            return filtered.enumerated().sorted { lhs, rhs in
                let a = lhs.element.specs?.seeders ?? -1
                let b = rhs.element.specs?.seeders ?? -1
                return a != b ? a > b : lhs.offset < rhs.offset
            }.map(\.element)
        case .size:
            return filtered.enumerated().sorted { lhs, rhs in
                let a = parseSizeGB(lhs.element.size)
                let b = parseSizeGB(rhs.element.size)
                return abs(a - b) > 0.01 ? a > b : lhs.offset < rhs.offset
            }.map(\.element)
        }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                // 搜片 / 直链输入胶囊
                HStack(spacing: 8) {
                    Image(systemName: CinemaStore.isDirectMediaLink(inputText) ? "link" : "magnifyingglass")
                        .foregroundStyle(CinemaStore.isDirectMediaLink(inputText) ? CinemaIOSTheme.amberGlow : CinemaIOSTheme.tertiary)
                    TextField("片名 / 磁力 / 115 分享链 / Hash", text: $inputText)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .submitLabel(.search)
                        .onSubmit {
                            Task { await store.searchOrResolveMedia(inputText) }
                        }
                    if !inputText.isEmpty {
                        Button { inputText = "" } label: {
                            Image(systemName: "xmark.circle.fill").foregroundStyle(CinemaIOSTheme.tertiary)
                        }
                    }
                    Button {
                        Task { await store.searchOrResolveMedia(inputText) }
                    } label: {
                        Text(store.isSearchingSources ? "检索中" : "查找")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(Color.black.opacity(0.92))
                            .padding(.horizontal, 14)
                            .frame(height: 32)
                            .background(CinemaIOSTheme.primary, in: Capsule())
                    }
                    .disabled(store.isSearchingSources || inputText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
                .padding(.horizontal, 12)
                .frame(height: 44)
                .cinemaGlassCapsule()

                HStack(spacing: 10) {
                    Button {
                        Task { await store.loadMediaJobs(refresh: true) }
                    } label: {
                        Label("刷新核实", systemImage: "arrow.clockwise")
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(CinemaIOSTheme.primary)
                            .frame(maxWidth: .infinity)
                            .frame(height: 38)
                            .cinemaGlassCapsule(interactive: true)
                    }
                    .disabled(store.isLoadingJobs)

                    Button {
                        Task { await store.triggerIngest(refreshOnly: false) }
                    } label: {
                        Label(store.isRunningIngest ? "整理中…" : "整理片库", systemImage: "wand.and.stars")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(Color.black.opacity(0.92))
                            .frame(maxWidth: .infinity)
                            .frame(height: 38)
                            .background(CinemaIOSTheme.primary, in: Capsule())
                    }
                    .disabled(store.isRunningIngest)
                }

                if let banner = store.ingestStatusBanner, !banner.isEmpty {
                    Text(banner)
                        .font(.system(size: 13))
                        .foregroundStyle(store.ingestBannerIsError ? CinemaIOSTheme.danger : CinemaIOSTheme.emerald)
                        .padding(12)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(
                            (store.ingestBannerIsError ? CinemaIOSTheme.danger : CinemaIOSTheme.emerald).opacity(0.12),
                            in: RoundedRectangle(cornerRadius: 10, style: .continuous)
                        )
                }

                if let sources = store.mediaSources, !sources.candidates.isEmpty {
                    let displayCandidates = filteredAndSorted(sources.candidates)
                    VStack(alignment: .leading, spacing: 10) {
                        HStack {
                            Text("候选片源 · \(sources.query)")
                                .font(.system(size: 15, weight: .semibold))
                                .foregroundStyle(CinemaIOSTheme.primary)
                            Spacer()
                            Text("\(displayCandidates.count) / \(sources.candidates.count)")
                                .font(.system(size: 12, design: .monospaced))
                                .foregroundStyle(CinemaIOSTheme.tertiary)
                        }

                        // 排序与筛选行（补齐仅中字 / 过滤死种 / 排序）
                        ScrollView(.horizontal, showsIndicators: false) {
                            HStack(spacing: 8) {
                                Menu {
                                    ForEach(CinemaIOSIngestSort.allCases) { s in
                                        Button {
                                            sortMode = s
                                        } label: {
                                            HStack {
                                                Text(s.rawValue)
                                                if sortMode == s { Image(systemName: "checkmark") }
                                            }
                                        }
                                    }
                                } label: {
                                    HStack(spacing: 4) {
                                        Image(systemName: "arrow.up.arrow.down").font(.system(size: 10.5))
                                        Text(sortMode.rawValue)
                                    }
                                    .font(.system(size: 12, weight: sortMode != .recommended ? .semibold : .medium))
                                    .foregroundStyle(sortMode != .recommended ? Color.black.opacity(0.92) : CinemaIOSTheme.secondary)
                                    .padding(.horizontal, 11)
                                    .frame(height: 28)
                                    .background(sortMode != .recommended ? CinemaIOSTheme.primary : Color.white.opacity(0.07), in: Capsule())
                                }

                                Button {
                                    zhSubOnly.toggle()
                                } label: {
                                    Text("仅中字")
                                        .font(.system(size: 12, weight: zhSubOnly ? .semibold : .medium))
                                        .foregroundStyle(zhSubOnly ? Color.black.opacity(0.92) : CinemaIOSTheme.secondary)
                                        .padding(.horizontal, 11)
                                        .frame(height: 28)
                                        .background(zhSubOnly ? CinemaIOSTheme.primary : Color.white.opacity(0.07), in: Capsule())
                                }

                                Button {
                                    hideDeadSeeds.toggle()
                                } label: {
                                    Text("过滤死种")
                                        .font(.system(size: 12, weight: hideDeadSeeds ? .semibold : .medium))
                                        .foregroundStyle(hideDeadSeeds ? Color.black.opacity(0.92) : CinemaIOSTheme.secondary)
                                        .padding(.horizontal, 11)
                                        .frame(height: 28)
                                        .background(hideDeadSeeds ? CinemaIOSTheme.primary : Color.white.opacity(0.07), in: Capsule())
                                }
                            }
                        }

                        if displayCandidates.isEmpty {
                            HStack(spacing: 10) {
                                Text("当前筛选隐藏了全部候选。")
                                    .font(.system(size: 13))
                                    .foregroundStyle(CinemaIOSTheme.secondary)
                                Button("显示全部") {
                                    zhSubOnly = false
                                    hideDeadSeeds = false
                                }
                                .font(.system(size: 12.5, weight: .semibold))
                                .foregroundStyle(CinemaIOSTheme.primary)
                            }
                            .padding(.vertical, 10)
                        } else {
                            // 无框细线列表（去灰卡片套娃）
                            VStack(spacing: 0) {
                                ForEach(Array(displayCandidates.prefix(24).enumerated()), id: \.element.id) { idx, cand in
                                    candidateRow(cand, query: sources.query)
                                    if idx < min(24, displayCandidates.count) - 1 {
                                        Divider().overlay(CinemaIOSTheme.hairline)
                                    }
                                }
                            }
                        }
                    }
                }

                if let jobsRes = store.mediaJobs {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("近期点播与入库任务（\(jobsRes.jobs.count)）")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(CinemaIOSTheme.primary)

                        if jobsRes.jobs.isEmpty {
                            Text("暂无点播任务记录。")
                                .font(.system(size: 13))
                                .foregroundStyle(CinemaIOSTheme.tertiary)
                                .padding(.vertical, 8)
                        } else {
                            VStack(spacing: 0) {
                                ForEach(Array(jobsRes.jobs.enumerated()), id: \.element.id) { idx, job in
                                    jobRow(job, refresh: jobsRes.refresh)
                                    if idx < jobsRes.jobs.count - 1 {
                                        Divider().overlay(CinemaIOSTheme.hairline)
                                    }
                                }
                            }
                        }
                    }

                    if !jobsRes.offlineTasks.isEmpty {
                        VStack(alignment: .leading, spacing: 8) {
                            Text("115 离线队列（\(jobsRes.offlineTasks.count)）")
                                .font(.system(size: 15, weight: .semibold))
                                .foregroundStyle(CinemaIOSTheme.primary)
                            VStack(spacing: 0) {
                                ForEach(Array(jobsRes.offlineTasks.enumerated()), id: \.element.id) { idx, task in
                                    VStack(alignment: .leading, spacing: 5) {
                                        Text(task.name)
                                            .font(.system(size: 13, weight: .medium))
                                            .foregroundStyle(CinemaIOSTheme.primary)
                                            .lineLimit(2)
                                        HStack(spacing: 8) {
                                            Text(task.status)
                                            if let pct = task.percent {
                                                Text(String(format: "%.0f%%", pct))
                                                    .foregroundStyle(CinemaIOSTheme.amberGlow)
                                            }
                                            if let sz = task.size { Text(sz) }
                                        }
                                        .font(.system(size: 11.5, design: .monospaced))
                                        .foregroundStyle(CinemaIOSTheme.secondary)
                                        if let pct = task.percent, pct > 0 && pct < 100 {
                                            CinemaIOSProgressBar(percent: pct, height: 3)
                                        }
                                    }
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .padding(.vertical, 10)
                                    if idx < jobsRes.offlineTasks.count - 1 {
                                        Divider().overlay(CinemaIOSTheme.hairline)
                                    }
                                }
                            }
                        }
                    }
                }
            }
            .padding(CinemaIOSTheme.gutter)
            .padding(.bottom, 32)
        }
        .background(CinemaIOSTheme.canvas)
        .navigationTitle("找片与入库")
        .navigationBarTitleDisplayMode(.inline)
        .navigationDestination(item: $openDetailID) { id in
            CinemaIOSDetailView(itemID: id)
        }
        .onChange(of: store.mediaSources?.query) { _, _ in
            submittedPicks.removeAll()
            failedPicks.removeAll()
            zhSubOnly = false
            hideDeadSeeds = true
            sortMode = .recommended
        }
        .onAppear {
            if inputText.isEmpty && !store.ingestQuery.isEmpty { inputText = store.ingestQuery }
            Task { await store.loadMediaJobs(silent: store.mediaJobs != nil) }
        }
        .task {
            var pollTick = 0
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(8))
                guard !Task.isCancelled else { break }
                if !store.isRunningIngest && !store.isLoadingJobs {
                    await store.loadMediaJobs(refresh: pollTick % 3 == 0, silent: true)
                    pollTick += 1
                }
            }
        }
    }

    private func candidateRow(_ cand: CinemaMediaCandidate, query: String) -> some View {
        let isSubmittingThis = (store.savingPick == cand.pick)
        let alreadySubmitted = submittedPicks.contains(cand.pick)
        let didFail = failedPicks.contains(cand.pick)
        return HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    if cand.recommended {
                        Text("推荐")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(Color.black.opacity(0.92))
                            .padding(.horizontal, 6)
                            .padding(.vertical, 1.5)
                            .background(CinemaIOSTheme.primary, in: Capsule())
                    }
                    Text(cand.title)
                        .font(.system(size: 13.5, weight: .medium))
                        .foregroundStyle(CinemaIOSTheme.primary)
                        .lineLimit(2)
                }
                Text(candidateSubtitle(cand))
                    .font(.system(size: 11.5, design: .monospaced))
                    .foregroundStyle(CinemaIOSTheme.tertiary)
                    .lineLimit(1)
            }
            Spacer(minLength: 6)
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
                Text(isSubmittingThis ? "提交中" : (alreadySubmitted ? "已提交" : (didFail ? "重试" : "入库")))
                    .font(.system(size: 12, weight: .semibold))
                    .foregroundStyle(alreadySubmitted || didFail ? .white : Color.black.opacity(0.92))
                    .padding(.horizontal, 12)
                    .frame(height: 30)
                    .background(
                        alreadySubmitted ? CinemaIOSTheme.emerald : (didFail ? CinemaIOSTheme.danger : CinemaIOSTheme.primary),
                        in: Capsule()
                    )
            }
            .disabled(store.savingPick != nil || alreadySubmitted)
        }
        .padding(.vertical, 11)
    }

    private func jobRow(_ job: CinemaMediaJob, refresh: CinemaMediaJobsRefresh?) -> some View {
        let st = CinemaJobStatusFormatter.label(for: job, refresh: refresh)
        return HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 3) {
                Text(job.title)
                    .font(.system(size: 13.5, weight: .semibold))
                    .foregroundStyle(CinemaIOSTheme.primary)
                    .lineLimit(1)
                Text(st.text)
                    .font(.system(size: 12))
                    .foregroundStyle(
                        job.status == "failed"
                            ? CinemaIOSTheme.danger
                            : (st.verifiedInLibrary ? CinemaIOSTheme.emerald : CinemaIOSTheme.amberGlow)
                    )
                if let msg = job.message, !msg.isEmpty {
                    Text(msg)
                        .font(.system(size: 11.5))
                        .foregroundStyle(CinemaIOSTheme.tertiary)
                        .lineLimit(2)
                }
            }
            Spacer(minLength: 8)
            if ["queued", "waiting"].contains(job.status) {
                Button("停止") {
                    Task { await store.stopDiscovery(job) }
                }
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(CinemaIOSTheme.secondary)
                .padding(.horizontal, 10)
                .frame(height: 28)
                .cinemaGlassCapsule(interactive: true)
            }
            if let eid = job.embyId, !eid.isEmpty {
                let isSeries = (job.embyType == "Series")
                let btnLabel: String = {
                    if isSeries { return "打开剧集" }
                    if let ep = job.episode { return "播第\(ep)集" }
                    return "播放"
                }()
                Button {
                    if isSeries {
                        openDetailID = eid
                    } else {
                        dismiss()
                        Task { await store.playItem(id: eid) }
                    }
                } label: {
                    Label(btnLabel, systemImage: isSeries ? "info.circle" : "play.fill")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 12)
                        .frame(height: 30)
                        .background(CinemaIOSTheme.amber, in: Capsule())
                }
            }
        }
        .padding(.vertical, 11)
    }

    private func candidateSubtitle(_ cand: CinemaMediaCandidate) -> String {
        var parts: [String] = []
        if let res = cand.specs?.resolution, !res.isEmpty { parts.append(res) }
        if cand.specs?.hasZhSub == true { parts.append("中字") }
        if let size = cand.size, !size.isEmpty { parts.append(size) }
        if let seeders = cand.specs?.seeders { parts.append("做种 \(seeders)") }
        if let ch = cand.channel, !ch.isEmpty { parts.append(ch) }
        return parts.joined(separator: " · ")
    }
}
