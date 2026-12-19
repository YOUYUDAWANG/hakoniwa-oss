import Foundation
import SwiftUI
import UIKit

/// 箱庭 iOS 端 T3 多机工坊操作层：全原生接口 (/api/t3/*) 与按需全屏 /t3-app/ 兜底联动。
@MainActor
extension HakoniwaModel {
    /// 三机当前需要注意或正在运行的顶层会话（供底栏状态点与虹夏中控页展示）。
    var t3ActiveThreads: [T3ThreadSummary] {
        guard let ov = t3Overview, ov.reachable else { return [] }
        return ov.threads.filter { !$0.settled && !$0.archived && ($0.isWaiting || $0.isFailed || $0.isLive) }
    }

    /// 需要本人拍板答复或出错的会话数量（驱动底栏「工坊」小琥珀点）。
    var t3AttentionCount: Int {
        guard let ov = t3Overview, ov.reachable else { return 0 }
        return ov.threads.filter { !$0.archived && $0.needsAttention }.count
    }

    /// 同步本机 T3 活跃手动会话摘要到灵动岛（有在跑或待拍板时点亮，全部停下自动收岛）。
    func syncT3LiveActivity() {
        guard let ov = t3Overview, ov.reachable else { return }
        let manual = ov.threads.filter { !$0.settled && !$0.archived && !$0.isDispatch }
        let waiting = manual.filter { $0.isWaiting }
        let running = manual.filter { $0.isLive && !$0.isWaiting }
        guard let lead = waiting.first ?? running.first else {
            LiveActivityController.shared.updateT3Summary(nil)
            return
        }
        let encEnv = T3WorkbenchURLBuilder.encodeSegment(lead.environmentId)
        let encTid = T3WorkbenchURLBuilder.encodeSegment(lead.threadId)
        let summary = T3LiveIslandSummary(
            waitingCount: waiting.count,
            runningCount: running.count,
            leadProject: lead.project,
            leadTitle: lead.title.isEmpty ? "工坊会话" : lead.title,
            leadThreadID: lead.threadId,
            deepLink: "hakoniwa://t3?env=\(encEnv)&thread=\(encTid)"
        )
        LiveActivityController.shared.updateT3Summary(summary)
    }

    func openT3Thread(_ target: T3ThreadJumpTarget, push: Bool = false) {
        if target.openFullWorkbench {
            activeT3FullWorkbench = target
            return
        }
        selectedTab = .workshop
        if push {
            if stagePath.last != .t3Thread(target) {
                stagePath.append(.t3Thread(target))
            }
        } else {
            stagePath = [.t3Thread(target)]
        }
    }

    /// 弹出当前最顶层的工坊详情会话（子代理返回父会话，或顶层会话返回列表）。
    func popT3Thread() {
        if case .t3Thread = stagePath.last {
            stagePath.removeLast()
        }
    }

    func openFullT3Workbench(environmentId: String = "", threadId: String = "", title: String = "完整工作台") {
        activeT3FullWorkbench = T3ThreadJumpTarget(
            threadId: threadId,
            environmentId: environmentId,
            title: title,
            openFullWorkbench: true
        )
    }

    func presentT3QuickCompose(project: String = "箱庭", environmentId: String = "", initialPrompt: String = "") {
        t3QuickComposeRequest = T3QuickComposeRequest(
            project: project,
            environmentId: environmentId,
            initialPrompt: initialPrompt
        )
    }

    private func t3DetailCacheKey(threadId: String, environmentId: String) -> String {
        "\(environmentId.trimmingCharacters(in: .whitespacesAndNewlines)):\(threadId.trimmingCharacters(in: .whitespacesAndNewlines))"
    }

    func cachedT3ThreadDetail(threadId: String, environmentId: String = "") -> T3ThreadDetailResponse? {
        let env = environmentId.trimmingCharacters(in: .whitespacesAndNewlines)
        if !env.isEmpty {
            return t3DetailCache[t3DetailCacheKey(threadId: threadId, environmentId: env)]?.detail
        }
        // 深链没有设备时只用唯一匹配。不能从别台机器借详情，更不能沿用其操作目标。
        let id = threadId.trimmingCharacters(in: .whitespacesAndNewlines)
        let matches = t3DetailCache.values.filter { $0.detail.meta.threadId == id }
        return matches.count == 1 ? matches.first?.detail : nil
    }

    @discardableResult
    func cacheT3ThreadDetail(_ detail: T3ThreadDetailResponse) -> Bool {
        let key = t3DetailCacheKey(threadId: detail.meta.threadId, environmentId: detail.meta.environmentId)
        guard !detail.meta.threadId.isEmpty else { return false }
        let terminal: Set<String> = ["interrupted", "cancelled", "canceled", "completed", "failed"]
        let cached = t3DetailCache[key]
        var finishedRunIDs = cached?.finishedRunIDs ?? []
        if let prior = cached?.detail {
            // 重型 Diff 响应可晚于 SSE；线程改名也会改 updatedAt，不能代替某轮的终态证据。
            let active = prior.meta.activeRunId
            let next = detail.meta.activeRunId
            if finishedRunIDs.contains(next) {
                return false
            }
            // 只认同一轮的 ID。投影可能裁切、重新编号；孤立的新轮要有明确更晚的开始时间。
            let moving = !active.isEmpty && !next.isEmpty && active != next
            let laterStart: Bool
            if !next.isEmpty, detail.meta.isLive,
               let oldStart = T3TimeFormat.parse(prior.meta.activeRunStartedAt),
               let newStart = T3TimeFormat.parse(detail.meta.activeRunStartedAt) {
                if active.isEmpty, terminal.contains(prior.meta.normalizedStatus), newStart < oldStart { return false }
                laterStart = moving && newStart > oldStart
            } else {
                laterStart = false
            }
            if !laterStart, let updated = T3TimeFormat.parse(detail.meta.updatedAt),
               let current = T3TimeFormat.parse(prior.meta.updatedAt), updated < current { return false }
            if !active.isEmpty, next != active || terminal.contains(detail.meta.normalizedStatus) {
                guard laterStart || detail.runs.contains(where: { $0.id == active && terminal.contains($0.status.lowercased()) }) else {
                    return false
                }
            }
            if active.isEmpty, next.isEmpty, !prior.runs.isEmpty {
                let oldIDs = Set(prior.runs.map(\.id).filter { !$0.isEmpty })
                let newIDs = Set(detail.runs.map(\.id).filter { !$0.isEmpty })
                let ended: (T3RunSummary) -> Bool = { !$0.id.isEmpty && terminal.contains($0.status.lowercased()) }
                let known = prior.runs.last(where: ended)
                let incoming = detail.runs.last(where: ended)
                if newIDs.isStrictSubset(of: oldIDs) {
                    // 都已结束时可只剩同一结果的后续附件；排队项与重新编号不能用来认领结果。
                    guard let known, let incoming,
                          known.id == incoming.id, known.status.lowercased() == incoming.status.lowercased()
                    else { return false }
                } else if let known, !detail.runs.contains(where: { $0.id == known.id && ended($0) }) {
                    // 裁切后两包可完全不相交。仅比较两轮自身的创建时间；completedAt 可能只是后续更新。
                    guard let incoming, !oldIDs.contains(incoming.id), !finishedRunIDs.contains(incoming.id),
                          let previous = T3TimeFormat.parse(known.createdAt),
                          let candidate = T3TimeFormat.parse(incoming.createdAt),
                          candidate > previous else { return false }
                }
            }
        }
        // 只在验收后记住终态 ID。历史裁切不复活旧轮，详情淘汰或退出登录时证据同时消失。
        if cached?.detail.runs != detail.runs {
            for run in detail.runs where !run.id.isEmpty && terminal.contains(run.status.lowercased()) {
                finishedRunIDs.insert(run.id)
            }
        }
        t3DetailCache[key] = (detail, finishedRunIDs)
        t3DetailCacheOrder.removeAll { $0 == key }
        t3DetailCacheOrder.append(key)
        while t3DetailCacheOrder.count > 20 {
            let oldest = t3DetailCacheOrder.removeFirst()
            t3DetailCache.removeValue(forKey: oldest)
        }
        return true
    }

    func loadT3OverviewIfNeeded(force: Bool = false) async {
        if t3Overview == nil || force {
            await loadT3Overview(force: force)
        }
    }

    func loadT3Overview(force: Bool = false) async {
        guard owner, let client else { return }
        if t3Loading && !force { return }
        let epoch = authEpoch
        t3Loading = true
        defer { t3Loading = false }
        do {
            let pair = try await client.getWithRaw("api/t3/overview", as: T3OverviewResponse.self, owner: true)
            guard epoch == authEpoch, owner else { return }
            t3Overview = pair.value
            snapshotCache.save(pair.raw, for: "t3_overview")
            t3Error = nil
            syncT3LiveActivity()
        } catch {
            guard epoch == authEpoch, owner else { return }
            t3Error = error.localizedDescription
        }
    }

    func loadT3Capabilities(environmentId: String = "", force: Bool = false) async -> T3CapabilitiesResponse? {
        guard owner, let client else { return nil }
        let key = environmentId.trimmingCharacters(in: .whitespacesAndNewlines)
        if !force, let cached = t3CapabilitiesByEnv[key], !cached.providers.isEmpty {
            return cached
        }
        var path = "api/t3/capabilities"
        if !key.isEmpty, let enc = key.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            path += "?env=\(enc)"
        }
        do {
            let res = try await client.get(path, as: T3CapabilitiesResponse.self, owner: true)
            t3CapabilitiesByEnv[key] = res
            if !res.environmentId.isEmpty {
                t3CapabilitiesByEnv[res.environmentId] = res
            }
            return res
        } catch {
            return t3CapabilitiesByEnv[key]
        }
    }

    func fetchT3ThreadDetail(
        threadId: String,
        environmentId: String = "",
        includeDiff: Bool = true,
        maxMessages: Int = 60
    ) async throws -> T3ThreadDetailResponse {
        guard requireOwner(), let client else { throw LifeFailure.notConfigured }
        let encTid = T3WorkbenchURLBuilder.encodeSegment(threadId)
        var query: [String] = [
            "include_diff=\(includeDiff ? "1" : "0")",
            "max_messages=\(max(1, min(maxMessages, 120)))",
        ]
        let cleanEnv = environmentId.trimmingCharacters(in: .whitespacesAndNewlines)
        if !cleanEnv.isEmpty, let encEnv = cleanEnv.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            query.append("env=\(encEnv)")
        }
        let detail = try await client.get("api/t3/threads/\(encTid)?\(query.joined(separator: "&"))", as: T3ThreadDetailResponse.self, owner: true)
        return detail
    }

    func uploadT3Attachment(
        data: Data,
        name: String = "photo.jpg",
        mimeType: String = "image/jpeg",
        environmentId: String = ""
    ) async throws -> T3MessageAttachment {
        guard requireOwner(), let client else { throw LifeFailure.notConfigured }
        let encName = name.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? "attachment.bin"
        var query = ["name=\(encName)"]
        let cleanEnv = environmentId.trimmingCharacters(in: .whitespacesAndNewlines)
        if !cleanEnv.isEmpty, let encEnv = cleanEnv.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            query.append("env=\(encEnv)")
        }
        let path = "api/t3/attachments?\(query.joined(separator: "&"))"
        let res = try await client.postBinary(path, data: data, mime: mimeType, as: T3UploadedAttachmentResponse.self, owner: true)
        return res.attachment
    }

    @discardableResult
    func startT3Thread(_ draft: T3StartDraft, initialMessageID: String) async throws -> T3ActionResult {
        guard requireOwner(), let client else { throw LifeFailure.notConfigured }
        guard !draft.prompt.isEmpty || !draft.attachments.isEmpty else {
            throw LifeFailure.http(400, "请先写清楚要交给工坊做的事")
        }
        let out = try await client.post(
            "api/t3/threads/start", json: draft.payload(initialMessageID: initialMessageID),
            as: T3ActionResult.self, owner: true
        )
        guard !out.threadId.isEmpty else { throw LifeFailure.t3StartUncertain }
        let devLabel = T3DeviceLabel.short(out.environmentLabel.isEmpty ? draft.environmentID : out.environmentLabel)
        showNotice("已在 \(devLabel) 开启工坊会话")
        Task { [weak self] in
            await self?.loadT3Overview(force: true)
        }
        return out
    }

    @discardableResult
    func sendT3Message(
        threadId: String,
        environmentId: String = "",
        message: String,
        mode: String = "auto",
        activeRunId: String = "",
        attachments: [T3MessageAttachment] = []
    ) async throws -> T3ActionResult {
        guard requireOwner(), let client else { throw LifeFailure.notConfigured }
        let clean = message.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty || !attachments.isEmpty else {
            throw LifeFailure.http(400, "请输入要发给会话的内容")
        }
        let encTid = T3WorkbenchURLBuilder.encodeSegment(threadId)
        var body: [String: Any] = ["message": clean, "mode": mode]
        if !environmentId.isEmpty { body["environment_id"] = environmentId }
        if mode == "steer" || !activeRunId.isEmpty { body["active_run_id"] = activeRunId }
        if !attachments.isEmpty { body["attachments"] = attachments.map(\.jsonPayload) }
        let out = try await client.post("api/t3/threads/\(encTid)/send", json: body, as: T3ActionResult.self, owner: true)
        Task { [weak self] in
            await self?.loadT3Overview(force: true)
            await self?.refreshDecideAndDesk()
        }
        return out
    }

    func configureT3Thread(
        threadId: String,
        environmentId: String = "",
        provider: String = "",
        model: String = "",
        modelOptions: [String: String]? = nil,
        interactionMode: String = "",
        runtimeMode: String = ""
    ) async throws {
        guard requireOwner(), let client else { throw LifeFailure.notConfigured }
        let encTid = T3WorkbenchURLBuilder.encodeSegment(threadId)
        var body: [String: Any] = [:]
        if !environmentId.isEmpty { body["environment_id"] = environmentId }
        if !provider.isEmpty { body["provider"] = provider }
        if !model.isEmpty { body["model"] = model }
        if let modelOptions, !modelOptions.isEmpty { body["model_options"] = modelOptions }
        if !interactionMode.isEmpty { body["interaction_mode"] = interactionMode }
        if !runtimeMode.isEmpty { body["runtime_mode"] = runtimeMode }
        _ = try await client.post("api/t3/threads/\(encTid)/configure", json: body, as: T3ActionResult.self, owner: true)
        Task { [weak self] in
            await self?.loadT3Overview(force: true)
        }
    }

    func t3QueueAction(
        threadId: String,
        environmentId: String = "",
        action: String,
        queuedRunId: String = "",
        targetRunId: String = ""
    ) async throws {
        guard requireOwner(), let client else { throw LifeFailure.notConfigured }
        let encTid = T3WorkbenchURLBuilder.encodeSegment(threadId)
        var body: [String: Any] = ["action": action]
        if !environmentId.isEmpty { body["environment_id"] = environmentId }
        if !queuedRunId.isEmpty { body["queued_run_id"] = queuedRunId }
        if !targetRunId.isEmpty { body["target_run_id"] = targetRunId }
        _ = try await client.post("api/t3/threads/\(encTid)/queue", json: body, as: T3ActionResult.self, owner: true)
        if action == "cancel" {
            showNotice("已撤回排队消息")
        } else if action == "promote_to_steer" {
            showNotice("已改为立即插话")
        }
    }

    func respondT3Thread(
        threadId: String,
        environmentId: String,
        request: T3PendingRequest,
        decision: String = "",
        answers: [String: T3Answer] = [:]
    ) async throws {
        guard requireOwner(), let client else { throw LifeFailure.notConfigured }
        let encTid = T3WorkbenchURLBuilder.encodeSegment(threadId)
        let body = try request.responseBody(environment: environmentId, decision: decision, answers: answers)
        _ = try await client.post("api/t3/threads/\(encTid)/respond", json: body, as: T3ActionResult.self, owner: true)
        showNotice("已答复，工坊继续推进")
        await loadT3Overview(force: true)
        await refreshDecideAndDesk()
    }

    func interruptT3Thread(threadId: String, environmentId: String, activeRunId: String, reason: String = "") async throws {
        guard requireOwner(), let client else { throw LifeFailure.notConfigured }
        let encTid = T3WorkbenchURLBuilder.encodeSegment(threadId)
        var body: [String: Any] = ["active_run_id": activeRunId]
        if !environmentId.isEmpty { body["environment_id"] = environmentId }
        if !reason.isEmpty { body["reason"] = reason }
        do {
            _ = try await client.post("api/t3/threads/\(encTid)/interrupt", json: body, as: T3ActionResult.self, owner: true)
        } catch {
            showNotice(error.localizedDescription)
            if case LifeFailure.http(409, _) = error { await loadT3Overview(force: true) }
            throw error
        }
        showNotice("已向原来那一轮发出停止请求")
        await loadT3Overview(force: true)
    }

    func organizeT3Thread(threadId: String, environmentId: String = "", action: String, value: String = "") async throws {
        guard requireOwner(), let client else { throw LifeFailure.notConfigured }
        let encTid = T3WorkbenchURLBuilder.encodeSegment(threadId)
        var body: [String: Any] = ["action": action]
        if !environmentId.isEmpty { body["environment_id"] = environmentId }
        if !value.isEmpty { body["value"] = value }
        _ = try await client.post("api/t3/threads/\(encTid)/organize", json: body, as: T3ActionResult.self, owner: true)
        switch action {
        case "settle": showNotice("这条会话已收尾")
        case "unsettle": showNotice("已恢复为活跃会话")
        case "archive": showNotice("已归档会话")
        case "unarchive": showNotice("已从归档恢复会话")
        case "pin": showNotice("已置顶会话")
        case "unpin": showNotice("已取消置顶")
        case "rename": showNotice("已更新会话标题")
        default: break
        }
        await loadT3Overview(force: true)
        await refreshDecideAndDesk()
    }

    @discardableResult
    func settleCompletedT3Threads(environmentId: String = "") async throws -> Int {
        guard requireOwner(), let client else { throw LifeFailure.notConfigured }
        var body: [String: Any] = [:]
        if !environmentId.isEmpty { body["environment_id"] = environmentId }
        let out = try await client.post("api/t3/threads/settle-completed", json: body, as: T3ActionResult.self, owner: true)
        showNotice(out.settled > 0 ? "已收尾 \(out.settled) 条跑完的会话" : "没有待收尾的已完成会话")
        await loadT3Overview(force: true)
        return out.settled
    }

    func searchT3Threads(query: String, environmentId: String = "") async throws -> [T3SearchMatch] {
        guard requireOwner(), let client else { throw LifeFailure.notConfigured }
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !q.isEmpty, let encQ = q.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) else { return [] }
        var path = "api/t3/search?q=\(encQ)&limit=16"
        if !environmentId.isEmpty, let encEnv = environmentId.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            path += "&env=\(encEnv)"
        }
        return try await client.get(path, as: T3SearchResponse.self, owner: true).matches
    }

    func fetchT3ArchivedThreads(environmentId: String = "") async throws -> [T3ThreadSummary] {
        guard requireOwner(), let client else { throw LifeFailure.notConfigured }
        var path = "api/t3/archived"
        let cleanEnv = environmentId.trimmingCharacters(in: .whitespacesAndNewlines)
        if !cleanEnv.isEmpty, let encEnv = cleanEnv.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            path += "?env=\(encEnv)"
        }
        return try await client.get(path, as: T3ArchivedListResponse.self, owner: true).threads
    }

    func fetchT3TurnDiff(
        threadId: String,
        environmentId: String = "",
        fromTurn: Int,
        toTurn: Int
    ) async throws -> T3TurnDiffResponse {
        guard requireOwner(), let client else { throw LifeFailure.notConfigured }
        let encTid = T3WorkbenchURLBuilder.encodeSegment(threadId)
        var query = ["from_turn=\(max(0, fromTurn))", "to_turn=\(max(fromTurn, toTurn))"]
        let cleanEnv = environmentId.trimmingCharacters(in: .whitespacesAndNewlines)
        if !cleanEnv.isEmpty, let encEnv = cleanEnv.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            query.append("env=\(encEnv)")
        }
        return try await client.get("api/t3/threads/\(encTid)/diff?\(query.joined(separator: "&"))", as: T3TurnDiffResponse.self, owner: true)
    }

    /// 订阅单条 T3 会话的节流 SSE 实时流（解析 `event: detail` 增量快照）。
    func streamT3ThreadDetail(
        threadId: String,
        environmentId: String = ""
    ) -> AsyncThrowingStream<T3ThreadDetailResponse, Error> {
        let encTid = T3WorkbenchURLBuilder.encodeSegment(threadId)
        let cleanEnv = environmentId.trimmingCharacters(in: .whitespacesAndNewlines)
        var path = "api/t3/threads/\(encTid)/stream"
        if !cleanEnv.isEmpty, let encEnv = cleanEnv.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            path += "?env=\(encEnv)"
        }
        guard owner, let client else {
            return AsyncThrowingStream { $0.finish(throwing: LifeFailure.notConfigured) }
        }
        let rawStream = client.streamSSE(path, owner: true)
        return AsyncThrowingStream { continuation in
            let task = Task {
                let decoder = JSONDecoder()
                decoder.keyDecodingStrategy = .convertFromSnakeCase
                do {
                    for try await ev in rawStream {
                        guard ev.event == "detail", let data = ev.data.data(using: .utf8) else { continue }
                        if let detail = try? decoder.decode(T3ThreadDetailResponse.self, from: data) {
                            continuation.yield(detail)
                        }
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    func loadT3AttachmentImage(
        attachmentId: String,
        environmentId: String = "",
        mimeType: String = ""
    ) async -> UIImage? {
        let aid = attachmentId.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !aid.isEmpty, owner else { return nil }
        let encAid = T3WorkbenchURLBuilder.encodeSegment(aid)
        var query: [String] = []
        let cleanEnv = environmentId.trimmingCharacters(in: .whitespacesAndNewlines)
        if !cleanEnv.isEmpty, let encEnv = cleanEnv.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            query.append("env=\(encEnv)")
        }
        let cleanMime = mimeType.trimmingCharacters(in: .whitespacesAndNewlines)
        if !cleanMime.isEmpty, let encMime = cleanMime.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            query.append("mime=\(encMime)")
        }
        let path = "api/t3/attachments/\(encAid)" + (query.isEmpty ? "" : "?\(query.joined(separator: "&"))")
        // 工坊附件与主聊一样：重新核对当前会话和原件，失败时不回退到旧图。
        guard let media = await fetchOwnMedia(path) else { return nil }
        return UIImage(data: media.data)
    }

    /// 统一解析 `hakoniwa://t3?...` 与 `hakoniwa://workshop?...` 深链（App 内跳转与 APNs 锁屏点按共用唯一入口）。
    @discardableResult
    func handleT3DeepLink(_ url: URL) -> Bool {
        let host = (url.host ?? "").lowercased()
        guard host == "workshop" || host == "t3" else { return false }
        let comps = URLComponents(url: url, resolvingAgainstBaseURL: false)
        let qItems = comps?.queryItems ?? []
        let tid = qItems.first(where: { $0.name == "thread" || $0.name == "thread_id" })?.value ?? ""
        let eid = qItems.first(where: { $0.name == "env" || $0.name == "environment_id" })?.value ?? ""
        let full = qItems.first(where: { $0.name == "full" })?.value == "1"
        dismissAllModals()
        selectedTab = .workshop
        if !tid.isEmpty || full {
            let matchedTitle = t3Overview?.threads.first(where: { $0.threadId == tid })?.title ?? "工坊会话"
            openT3Thread(T3ThreadJumpTarget(threadId: tid, environmentId: eid, title: matchedTitle, openFullWorkbench: full))
        } else {
            stagePath = []
        }
        return true
    }
}
