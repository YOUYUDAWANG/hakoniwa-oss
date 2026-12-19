import SwiftUI

/// 入库任务页：在线歌送往曲库的真实进度，和「下载到本机」是两件不同的事——
/// 入库发生在服务端，本页只读回任务状态，并支持对服务端任务进行暂停 / 恢复 / 排除 / 重试。
struct MacIngestJobsView: View {
    @Bindable var store: YinqiStore
    let onNavigate: (MacDetailRoute) -> Void

    @State private var busyJobIDs: Set<String> = []

    private var activeJobs: [IngestJob] {
        store.ingestJobs.filter { !$0.isComplete && !$0.isFailed && !$0.isPaused && !$0.isExcluded }
    }
    private var pausedJobs: [IngestJob] {
        store.ingestJobs.filter(\.isPaused)
    }
    private var failedJobs: [IngestJob] {
        store.ingestJobs.filter(\.isFailed)
    }
    private var excludedJobs: [IngestJob] {
        store.ingestJobs.filter(\.isExcluded)
    }
    private var completedJobs: [IngestJob] {
        store.ingestJobs.filter(\.isComplete)
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                HStack(alignment: .firstTextBaseline) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("入库任务")
                            .font(.system(size: 32, weight: .bold))
                            .tracking(-0.7)
                        Text("在线歌送到服务端曲库的过程 · 与本机下载互不影响")
                            .font(.system(size: 13))
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button {
                        Task { await store.refreshIngestJobs() }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                            .font(.system(size: 12.5, weight: .semibold))
                            .frame(width: 30, height: 30)
                    }
                    .buttonStyle(MacAlbumActionStyle())
                    .help("刷新任务状态")
                }

                if !store.ingestJobsAvailable {
                    ContentUnavailableView(
                        "入库服务未连接",
                        systemImage: "server.rack",
                        description: Text("箱庭的在线入库服务暂时不可用，本机播放和下载不受影响")
                    )
                    .frame(maxWidth: .infinity, minHeight: 240)
                } else if store.ingestJobs.isEmpty {
                    ContentUnavailableView(
                        "暂无入库任务",
                        systemImage: "tray",
                        description: Text("在在线歌上右键选择「加入曲库」，提交后这里会显示真实进度")
                    )
                    .frame(maxWidth: .infinity, minHeight: 240)
                } else {
                    if !activeJobs.isEmpty {
                        jobSection(title: "进行中", jobs: activeJobs)
                    }
                    if !pausedJobs.isEmpty {
                        jobSection(title: "已暂停", jobs: pausedJobs)
                    }
                    if !failedJobs.isEmpty {
                        jobSection(title: "失败", jobs: failedJobs)
                    }
                    if !excludedJobs.isEmpty {
                        jobSection(title: "已排除", jobs: excludedJobs)
                    }
                    if !completedJobs.isEmpty {
                        jobSection(title: "已完成", jobs: completedJobs)
                    }
                }
            }
            .padding(.horizontal, 36)
            .padding(.top, 44)
            .padding(.bottom, 108)
        }
        .scrollIndicators(.hidden)
        .background(YinqiTheme.canvas)
        .task {
            // 视图生命周期内跟随任务节奏刷新：有活跃任务 4 秒一轮，空闲 20 秒一轮。
            while !Task.isCancelled {
                await store.refreshIngestJobs()
                let interval: Duration = store.activeIngestJobCount > 0 ? .seconds(4) : .seconds(20)
                try? await Task.sleep(for: interval)
            }
        }
    }

    private func jobSection(title: String, jobs: [IngestJob]) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 6) {
                Text(title)
                    .font(.system(size: 17, weight: .semibold))
                Text("\(jobs.count)")
                    .font(.system(size: 12).monospacedDigit())
                    .foregroundStyle(.secondary)
            }
            VStack(spacing: 0) {
                ForEach(jobs) { job in
                    jobRow(job)
                    if job.id != jobs.last?.id {
                        Divider().opacity(0.45).padding(.leading, 46)
                    }
                }
            }
        }
    }

    private func jobRow(_ job: IngestJob) -> some View {
        let isBusy = busyJobIDs.contains(job.id)
        return HStack(spacing: 12) {
            statusIcon(job)
                .frame(width: 28, height: 28)

            Button {
                openCompletedJob(job)
            } label: {
                VStack(alignment: .leading, spacing: 2) {
                    Text(job.title)
                        .font(.system(size: 13.5, weight: .medium))
                        .foregroundStyle(job.isExcluded ? .secondary : YinqiTheme.primary)
                        .lineLimit(1)
                    HStack(spacing: 5) {
                        if !job.artist.isEmpty {
                            Text(job.artist)
                        }
                        if let source = job.source, !source.isEmpty {
                            Text("·").foregroundStyle(.quaternary)
                            Text(OnlinePlatformSource(rawValue: source.lowercased())?.label ?? source)
                        }
                    }
                    .font(.system(size: 11.5))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    if let detail = job.detail, !detail.isEmpty, (job.isFailed || job.isPaused || job.isExcluded) {
                        Text(detail)
                            .font(.system(size: 11))
                            .foregroundStyle(.secondary)
                            .lineLimit(2)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .allowsHitTesting(job.isComplete)

            HStack(spacing: 6) {
                if isBusy {
                    ProgressView().controlSize(.mini)
                        .frame(width: 24, height: 24)
                } else {
                    if job.canPause {
                        controlButton("暂停", icon: "pause.fill") {
                            control(job, action: .pause)
                        }
                    }
                    if job.canResume {
                        controlButton("恢复", icon: "play.fill") {
                            control(job, action: .resume)
                        }
                    }
                    if job.canRetry {
                        controlButton("重试", icon: "arrow.clockwise") {
                            retry(job)
                        }
                    }
                    if job.canExclude {
                        Button {
                            control(job, action: .exclude)
                        } label: {
                            Image(systemName: "xmark")
                                .font(.system(size: 10.5, weight: .semibold))
                                .foregroundStyle(.secondary)
                                .frame(width: 26, height: 26)
                                .background(Color.primary.opacity(0.05), in: Circle())
                        }
                        .buttonStyle(.plain)
                        .help("排除此入库任务")
                    }
                }

                if !job.canRetry && !job.canPause && !job.canResume {
                    Text(job.statusLabel)
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(job.isComplete ? YinqiTheme.primary : .secondary)
                    if job.isComplete {
                        Image(systemName: "chevron.right")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(.tertiary)
                    }
                }
            }
        }
        .padding(.vertical, 7)
        .contextMenu {
            if job.canPause {
                Button("暂停入库") { control(job, action: .pause) }
            }
            if job.canResume {
                Button("恢复入库") { control(job, action: .resume) }
            }
            if job.canRetry {
                Button("重试入库") { retry(job) }
            }
            if job.canExclude {
                Divider()
                Button("排除任务", role: .destructive) { control(job, action: .exclude) }
            }
        }
    }

    private func controlButton(_ title: String, icon: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 4) {
                Image(systemName: icon)
                    .font(.system(size: 9.5, weight: .semibold))
                Text(title)
                    .font(.system(size: 12, weight: .semibold))
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 5)
        }
        .buttonStyle(MacAlbumActionStyle())
    }

    private func statusIcon(_ job: IngestJob) -> some View {
        Group {
            if job.isComplete {
                Image(systemName: "checkmark.circle.fill")
                    .foregroundStyle(.green)
            } else if job.isFailed {
                Image(systemName: "exclamationmark.circle.fill")
                    .foregroundStyle(YinqiTheme.amber)
            } else if job.isPaused {
                Image(systemName: "pause.circle.fill")
                    .foregroundStyle(.secondary)
            } else if job.isExcluded {
                Image(systemName: "nosign")
                    .foregroundStyle(.tertiary)
            } else {
                ProgressView().controlSize(.mini)
            }
        }
        .font(.system(size: 16))
    }

    private func control(_ job: IngestJob, action: IngestJobControlAction) {
        guard !busyJobIDs.contains(job.id) else { return }
        busyJobIDs.insert(job.id)
        Task {
            defer { busyJobIDs.remove(job.id) }
            do {
                try await store.library.controlIngestJob(job, action: action)
                switch action {
                case .pause: store.showToast("已暂停入库「\(job.title)」")
                case .resume: store.showToast("已恢复入库「\(job.title)」")
                case .exclude: store.showToast("已排除入库任务「\(job.title)」")
                }
                await store.refreshIngestJobs()
            } catch {
                store.showToast("\(action.label)入库任务失败，请稍后重试")
            }
        }
    }

    private func retry(_ job: IngestJob) {
        guard !busyJobIDs.contains(job.id) else { return }
        busyJobIDs.insert(job.id)
        Task {
            defer { busyJobIDs.remove(job.id) }
            do {
                try await store.library.retryIngestJob(job)
                store.showToast("已重新提交入库「\(job.title)」")
                await store.refreshIngestJobs()
            } catch {
                store.showToast("重试入库失败，请稍后重试")
            }
        }
    }

    private func openCompletedJob(_ job: IngestJob) {
        guard job.isComplete else { return }
        if let libID = job.libraryId, !libID.isEmpty, let local = store.database.song(id: libID) {
            store.player.replaceQueue([local], at: 0, playSource: "library")
            return
        }
        Task {
            _ = await store.syncCatalog()
            if let libID = job.libraryId, !libID.isEmpty, let local = store.database.song(id: libID) {
                store.player.replaceQueue([local], at: 0, playSource: "library")
            } else {
                store.showToast("曲库正在索引这首歌，稍后再点即可播放")
            }
        }
    }
}
