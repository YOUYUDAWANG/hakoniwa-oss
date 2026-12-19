import AppKit
import Foundation
import UserNotifications

struct HKCurtainTask: Identifiable, Equatable {
    let id: String
    let taskID: Int?
    let threadID: Int?
    let activeMessageID: Int?
    let generation: Int
    let isTaskThread: Bool
    let kindLabel: String
    let title: String
    let phase: String
    let statusText: String
    let deliverablesCount: Int
    let planBadge: String
    let taskSource: String
    let stoppable: Bool
    let stopping: Bool

    var needsAttention: Bool {
        phase == "waiting_user" || phase == "stalled"
    }

    var attentionBadge: String {
        if phase == "waiting_user" { return "待确认" }
        if phase == "stalled" { return "已停滞" }
        return ""
    }
}

struct HKCurtainTaskReceipt: Identifiable, Equatable {
    let id: Int
    let taskThreadID: Int
    let generation: Int
    let receiptKind: String
    let title: String
    let summary: String
    let deliverablesCount: Int
    let createdAt: String
}

struct HKCurtainDecisionPreview: Equatable {
    let count: Int
    let topTitle: String
}

// MARK: - 统一 SSE 解码器（供刘海幕布与实时电话共用，严格对齐后端 plain_chat.py 事件契约）

enum HKChatSSEEvent {
    case start(assistantID: Int?, threadID: Int?)
    case snapshot(text: String)
    case done(text: String, status: String)
    case error(detail: String)
}

struct HKChatSSEDecoder {
    private var eventName = ""
    private var pendingEventID: Int? = nil
    private var dataLines: [String] = []
    private(set) var committedEventID: Int = 0

    init(initialEventID: Int = 0) {
        self.committedEventID = initialEventID
    }

    mutating func feedLine(_ line: String) -> HKChatSSEEvent? {
        if line.isEmpty {
            return flush()
        }
        if line.hasPrefix("id:") {
            let raw = line.dropFirst(3).trimmingCharacters(in: .whitespaces)
            if let n = Int(raw), n > 0 { pendingEventID = n }
            return nil
        }
        if line.hasPrefix("event:") {
            eventName = line.dropFirst(6).trimmingCharacters(in: .whitespaces)
            return nil
        }
        if line.hasPrefix("data:") {
            var val = String(line.dropFirst(5))
            if val.hasPrefix(" ") { val.removeFirst() }
            dataLines.append(val)
            return nil
        }
        return nil
    }

    mutating func finish() -> HKChatSSEEvent? {
        flush()
    }

    /// 按原始 UTF-8 字节逐行切分 SSE 流并**保留空行**（Apple 的 URLSession.AsyncBytes.lines 会静默吞掉空行，导致 SSE 帧永远无法 flush）。
    /// `onLine` 返回 false 时立即中止读取。
    static func forEachLine(
        in bytes: URLSession.AsyncBytes,
        onLine: (String) -> Bool
    ) async throws {
        var lineBytes: [UInt8] = []
        lineBytes.reserveCapacity(512)
        for try await byte in bytes {
            if Task.isCancelled { break }
            if byte == 0x0A { // '\n'
                if lineBytes.last == 0x0D { // '\r'
                    lineBytes.removeLast()
                }
                let line = String(decoding: lineBytes, as: UTF8.self)
                lineBytes.removeAll(keepingCapacity: true)
                if !onLine(line) { return }
            } else {
                lineBytes.append(byte)
            }
        }
        if !lineBytes.isEmpty && !Task.isCancelled {
            if lineBytes.last == 0x0D { lineBytes.removeLast() }
            let line = String(decoding: lineBytes, as: UTF8.self)
            _ = onLine(line)
        }
    }

    private mutating func flush() -> HKChatSSEEvent? {
        guard !dataLines.isEmpty else {
            eventName = ""
            pendingEventID = nil
            return nil
        }
        let payloadText = dataLines.joined(separator: "\n")
        let ev = eventName
        let eid = pendingEventID
        eventName = ""
        pendingEventID = nil
        dataLines.removeAll(keepingCapacity: true)

        guard let data = payloadText.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return nil
        }
        // 仅在完整 JSON 帧解析成功后才推进事件游标
        if let eid, eid > committedEventID {
            committedEventID = eid
        }

        switch ev {
        case "start":
            let assistantID = ((obj["assistant"] as? [String: Any])?["id"] as? NSNumber)?.intValue
            let threadID = ((obj["thread"] as? [String: Any])?["id"] as? NSNumber)?.intValue
                ?? (obj["thread_id"] as? NSNumber)?.intValue
            return .start(assistantID: assistantID, threadID: threadID)
        case "nijika":
            let snap = Self.extractText(from: obj)
            return snap.isEmpty ? nil : .snapshot(text: snap)
        case "done":
            let msg = (obj["message"] as? [String: Any]) ?? (obj["assistant"] as? [String: Any]) ?? obj
            let finalText = Self.extractText(from: msg)
            let status = (msg["status"] as? String) ?? (obj["status"] as? String) ?? "done"
            return .done(text: finalText, status: status)
        case "error":
            let msg = (obj["message"] as? [String: Any]) ?? obj
            let detail = (msg["error"] as? String)
                ?? (obj["detail"] as? String)
                ?? (obj["error"] as? String)
                ?? "这一轮回答出错"
            return .error(detail: detail)
        default:
            return nil
        }
    }

    static func extractText(from obj: [String: Any]) -> String {
        if let msg = obj["message"] as? [String: Any] {
            let nested = extractText(from: msg)
            if !nested.isEmpty { return nested }
        }
        if let msg = obj["assistant"] as? [String: Any] {
            let nested = extractText(from: msg)
            if !nested.isEmpty { return nested }
        }
        if let parts = obj["parts"] as? [[String: Any]] {
            let joined = parts.compactMap { p -> String? in
                guard (p["type"] as? String) == "text" else { return nil }
                return p["text"] as? String
            }.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            if !joined.isEmpty { return joined }
        }
        if let t = obj["text"] as? String {
            return t.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        return ""
    }
}

/// 刘海幕布 2.0 原生认证数据与对话客户端：
/// - 全部请求走 HakoniwaAPIClient.shared（仅 Cookie + 精确同源 Origin）；
/// - 严格按 (turnEpoch, start.assistant.id) 绑定当轮回复与诚实停止，杜绝旧回执取消新一轮或开流前假停；
/// - 异常断流及未结算 EOF 自动限次按 /events?after= 续接；
/// - 免打扰严格区分 dnd_active / quiet_active / silent_delivery_active，拒绝旧版本轮询回退，409 核对 dnd_until 避免盲覆盖。
@MainActor
final class NotchCurtainClient: ObservableObject {
    static let shared = NotchCurtainClient()

    @Published var inputText: String = ""
    @Published private(set) var lastUserLine: String = ""
    @Published private(set) var replyText: String = ""
    @Published private(set) var isSending: Bool = false
    @Published private(set) var isStopping: Bool = false
    @Published private(set) var statusNotice: String = ""
    @Published private(set) var unauthorized: Bool = false

    @Published private(set) var activeTasks: [HKCurtainTask] = []
    @Published private(set) var attentionTaskCount: Int = 0
    @Published private(set) var recentReceipts: [HKCurtainTaskReceipt] = []
    @Published private(set) var tasksSampledAt: String = ""
    @Published private(set) var decisionPreview = HKCurtainDecisionPreview(count: 0, topTitle: "")

    @Published private(set) var dndActive: Bool = false
    @Published private(set) var quietActive: Bool = false
    @Published private(set) var silentDeliveryActive: Bool = false
    @Published private(set) var dndShortLabel: String = ""
    @Published private(set) var policyVersion: Int = 0
    @Published private(set) var dndBusy: Bool = false
    @Published private(set) var eventTasksMode: String = "off"
    @Published private(set) var eventModeBusy: Bool = false

    private var lastDndUntilRaw: String? = nil
    private var mainThreadID: Int?
    private var turnEpoch: Int = 0
    private var activeMessageID: Int?
    private var pendingStopEpoch: Int?
    private var activeStreamTask: Task<Void, Never>?
    private var pollTimer: Timer?
    private var started = false
    private var notifiedAlertKeys: Set<String> = []
    private var hasSeededAlertKeys = false

    private init() {}

    func startPolling() {
        guard !started else { return }
        started = true
        pollTimer?.invalidate()
        pollTimer = Timer.scheduledTimer(withTimeInterval: 20, repeats: true) { [weak self] _ in
            Task { @MainActor in
                await self?.refreshAll()
            }
        }
        Task { await refreshAll() }
    }

    func stopPolling() {
        started = false
        pollTimer?.invalidate()
        pollTimer = nil
        activeStreamTask?.cancel()
        activeStreamTask = nil
    }

    func refreshAll() async {
        // 先同步免打扰策略，确保随后评估任务分级提醒时严格遵守最新 DND/静默窗口
        await refreshPolicy()
        await withTaskGroup(of: Void.self) { group in
            group.addTask { await self.refreshMainThreadAndSideTasks() }
            group.addTask { await self.refreshDecideSummary() }
        }
    }

    // MARK: - 快捷对话（POST /api/chat/bubble + 统一 SSE 解码 + EOF/断流续接 + 诚实停止）

    func sendQuickMessage(_ rawText: String? = nil) {
        let text = (rawText ?? inputText).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !isSending else { return }
        if rawText == nil { inputText = "" }
        turnEpoch += 1
        let myEpoch = turnEpoch
        lastUserLine = text
        replyText = ""
        statusNotice = ""
        isSending = true
        isStopping = false
        activeMessageID = nil
        pendingStopEpoch = nil

        activeStreamTask?.cancel()
        activeStreamTask = Task { [weak self] in
            guard let self else { return }
            await self.runBubbleStream(text: text, epoch: myEpoch)
        }
    }

    private func runBubbleStream(text: String, epoch: Int) async {
        defer {
            if self.turnEpoch == epoch {
                self.isSending = false
                self.isStopping = false
            }
        }
        guard let req = HakoniwaAPIClient.shared.makeRequest(
            path: "api/chat/bubble",
            method: "POST",
            jsonBody: ["text": text, "reply_form": "bubble"],
            accept: "text/event-stream",
            timeout: 180
        ) else {
            if turnEpoch == epoch { statusNotice = "服务器地址配置异常" }
            return
        }

        var decoder = HKChatSSEDecoder()
        var settled = false
        do {
            let (bytes, http) = try await HakoniwaAPIClient.shared.bytes(for: req)
            guard turnEpoch == epoch else { return }
            if http.statusCode == 401 || http.statusCode == 403 {
                unauthorized = true
                statusNotice = "请先在箱庭主窗口登录"
                return
            }
            if http.statusCode == 409 {
                statusNotice = "小夏正在回答上一句，稍后再试"
                return
            }
            guard (200..<300).contains(http.statusCode) else {
                statusNotice = "发送失败（HTTP \(http.statusCode)）"
                return
            }
            unauthorized = false
            settled = try await consumeSSEBytes(bytes, decoder: &decoder, epoch: epoch)
        } catch is CancellationError {
            return
        } catch {
            // 下面统一走限次续接
        }

        // 无论异常断流还是未收到终帧的 EOF，只要已拿到 messageID，自动限次续接 /events?after=
        var retries = 0
        while !settled, turnEpoch == epoch, let mid = activeMessageID, retries < 2 {
            retries += 1
            try? await Task.sleep(nanoseconds: 350_000_000)
            guard turnEpoch == epoch else { return }
            settled = await reconnectMessageEvents(messageID: mid, decoder: &decoder, epoch: epoch)
        }
        if !settled && turnEpoch == epoch && statusNotice.isEmpty {
            statusNotice = "连接中断，可点主窗口查看完整回答"
        }
    }

    private func reconnectMessageEvents(messageID: Int, decoder: inout HKChatSSEDecoder, epoch: Int) async -> Bool {
        guard let req = HakoniwaAPIClient.shared.makeRequest(
            path: "api/chat/messages/\(messageID)/events?after=\(decoder.committedEventID)",
            method: "GET",
            accept: "text/event-stream",
            timeout: 90
        ) else { return false }
        do {
            let (bytes, http) = try await HakoniwaAPIClient.shared.bytes(for: req)
            guard turnEpoch == epoch, (200..<300).contains(http.statusCode) else { return false }
            return try await consumeSSEBytes(bytes, decoder: &decoder, epoch: epoch)
        } catch {
            return false
        }
    }

    private func consumeSSEBytes(_ bytes: URLSession.AsyncBytes, decoder: inout HKChatSSEDecoder, epoch: Int) async throws -> Bool {
        var settled = false

        func handle(_ ev: HKChatSSEEvent) {
            guard turnEpoch == epoch else { return }
            switch ev {
            case .start(let assistantID, let threadID):
                if let aid = assistantID, aid > 0 {
                    self.activeMessageID = aid
                    if self.pendingStopEpoch == epoch {
                        self.pendingStopEpoch = nil
                        self.dispatchStopRequest(messageID: aid, epoch: epoch)
                    }
                }
                if let tid = threadID, tid > 0 {
                    self.mainThreadID = tid
                }
            case .snapshot(let text):
                self.replyText = text
            case .done(let text, let status):
                if !text.isEmpty {
                    self.replyText = text
                }
                if status == "stopped" {
                    self.statusNotice = "已停下"
                } else if status == "error" || status == "failed" {
                    if self.statusNotice.isEmpty { self.statusNotice = "这一轮未完成" }
                }
                settled = true
            case .error(let detail):
                self.statusNotice = detail
                settled = true
            }
        }

        try await HKChatSSEDecoder.forEachLine(in: bytes) { line in
            if Task.isCancelled || turnEpoch != epoch { return false }
            if let ev = decoder.feedLine(line) {
                handle(ev)
                if settled { return false }
            }
            return true
        }
        if !settled, let trailing = decoder.finish() {
            handle(trailing)
        }
        return settled
    }

    /// 诚实停止当前回答：开流前挂起待停止意图（收到 start.assistant.id 立即发 stop），绝不假停，旧代次回执不污染新轮次
    func stopActiveReply() {
        guard isSending, !isStopping else { return }
        let myEpoch = turnEpoch
        isStopping = true
        guard let mid = activeMessageID else {
            pendingStopEpoch = myEpoch
            statusNotice = "已请求停止，等待服务确认编号…"
            return
        }
        statusNotice = "正在发出停止指令…"
        dispatchStopRequest(messageID: mid, epoch: myEpoch)
    }

    private func dispatchStopRequest(messageID: Int, epoch: Int) {
        Task { [weak self] in
            guard let self else { return }
            guard let req = HakoniwaAPIClient.shared.makeRequest(
                path: "api/chat/messages/\(messageID)/stop",
                method: "POST",
                jsonBody: [:],
                timeout: 12
            ) else {
                if self.turnEpoch == epoch { self.isStopping = false }
                return
            }
            do {
                let (data, http) = try await HakoniwaAPIClient.shared.data(for: req)
                guard self.turnEpoch == epoch else { return }
                let obj = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
                let st = (obj["status"] as? String) ?? ""
                let detail = (obj["detail"] as? String) ?? ""
                if http.statusCode == 202 || st == "stopping" {
                    // 202：保持 SSE 续接直到真正收到 done(stopped)
                    self.statusNotice = detail.isEmpty ? "已发出停止指令，等待后台安全停下…" : detail
                } else if http.statusCode == 200 {
                    let stoppedFlag = obj["stopped"] as? Bool
                    if stoppedFlag == false && (st == "done" || st == "failed") {
                        self.statusNotice = detail.isEmpty ? "这一轮已完成，已保留完整回答" : detail
                    } else {
                        self.statusNotice = detail.isEmpty ? "已停下" : detail
                    }
                    self.activeStreamTask?.cancel()
                    self.isSending = false
                    self.isStopping = false
                } else {
                    self.statusNotice = detail.isEmpty ? "停止尚未确认（HTTP \(http.statusCode)）" : detail
                    self.isStopping = false
                }
            } catch {
                if self.turnEpoch == epoch {
                    self.statusNotice = "停止指令网络失败，请稍后确认"
                    self.isStopping = false
                }
            }
        }
    }

    // MARK: - 统一任务源去重（/api/chat/tasks + /api/chat/tasks/receipts + /api/chat/side）、分级克制提醒与诚实停止

    func refreshMainThreadAndSideTasks() async {
        if mainThreadID == nil,
           let req = HakoniwaAPIClient.shared.makeRequest(path: "api/chat/current", method: "GET", timeout: 10),
           let (data, http) = try? await HakoniwaAPIClient.shared.data(for: req),
           http.statusCode == 200,
           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            if let tid = (obj["thread_id"] as? NSNumber)?.intValue, tid > 0 {
                mainThreadID = tid
            } else if let thread = obj["thread"] as? [String: Any],
                      let tid = (thread["id"] as? NSNumber)?.intValue, tid > 0 {
                mainThreadID = tid
            }
        }

        // 1) 并行拉取权威任务次对话列表、幂等回执列表与旧侧栏后台任务
        async let taskThreadsResult = fetchJSONObject(path: "api/chat/tasks?limit=20")
        async let receiptsResult = fetchJSONObject(path: "api/chat/tasks/receipts?limit=12")
        let sidePath = mainThreadID.map { "api/chat/side?thread=\($0)" } ?? "api/chat/side"
        async let sideResult = fetchJSONObject(path: sidePath)

        let (tasksRes, receiptsRes, sideRes) = await (taskThreadsResult, receiptsResult, sideResult)

        if tasksRes.unauthorized || sideRes.unauthorized {
            unauthorized = true
            return
        }
        if tasksRes.obj != nil || sideRes.obj != nil {
            unauthorized = false
        }

        // 2) 解析幂等任务回执（捕获 15m 停滞看门狗回执与静默完成回执）
        var parsedReceipts: [HKCurtainTaskReceipt] = []
        var stalledGenByThread: [Int: (generation: Int, summary: String)] = [:]
        if let rObj = receiptsRes.obj, let rows = rObj["receipts"] as? [[String: Any]] {
            for row in rows {
                guard let rid = (row["id"] as? NSNumber)?.intValue,
                      let tid = (row["task_thread_id"] as? NSNumber)?.intValue else { continue }
                let gen = (row["generation"] as? NSNumber)?.intValue ?? 0
                let kind = ((row["receipt_kind"] as? String) ?? "done").lowercased()
                let title = ((row["title"] as? String) ?? "后台任务").trimmingCharacters(in: .whitespacesAndNewlines)
                let summary = ((row["summary"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let deliv = (row["deliverables_count"] as? NSNumber)?.intValue ?? 0
                let createdAt = (row["created_at"] as? String) ?? ""
                parsedReceipts.append(HKCurtainTaskReceipt(
                    id: rid,
                    taskThreadID: tid,
                    generation: gen,
                    receiptKind: kind,
                    title: title.isEmpty ? "后台任务" : title,
                    summary: summary,
                    deliverablesCount: deliv,
                    createdAt: createdAt
                ))
                if kind == "stalled", stalledGenByThread[tid] == nil {
                    stalledGenByThread[tid] = (generation: gen, summary: summary)
                }
            }
            recentReceipts = parsedReceipts
        }

        // 3) 解析权威任务次对话（/api/chat/tasks），并按 (thread_id, generation) 合并 stalled 看门狗态
        var unified: [HKCurtainTask] = []
        var seenThreadIDs: Set<Int> = []
        var seenNormalizedTitles: Set<String> = []

        if let tObj = tasksRes.obj, let rawTaskThreads = tObj["tasks"] as? [[String: Any]] {
            for row in rawTaskThreads {
                guard let tid = (row["thread_id"] as? NSNumber)?.intValue ?? (row["id"] as? NSNumber)?.intValue,
                      tid > 0 else { continue }
                seenThreadIDs.insert(tid)
                let rawStatus = ((row["raw_status"] as? String) ?? (row["status"] as? String) ?? "").lowercased()
                let displayStatus = ((row["status"] as? String) ?? rawStatus).lowercased()
                let gen = (row["generation"] as? NSNumber)?.intValue ?? 0
                let title = ((row["title"] as? String) ?? "后台任务").trimmingCharacters(in: .whitespacesAndNewlines)
                let specLabel = ((row["specialist_label"] as? String) ?? "小夏").trimmingCharacters(in: .whitespacesAndNewlines)
                let progress = ((row["progress_label"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let summary = ((row["summary"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let delivCount = (row["deliverables_count"] as? NSNumber)?.intValue ?? 0
                let planProgress = row["plan_progress"] as? [String: Any]
                let planBadge = ((planProgress?["badge"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let taskSource = ((row["task_source"] as? String) ?? "user").lowercased()
                let amid = (row["active_message_id"] as? NSNumber)?.intValue
                let stoppable = (row["stoppable"] as? Bool) ?? false
                let stopping = (row["stopping"] as? Bool) ?? (displayStatus == "stopping")

                var effectivePhase = displayStatus
                var statusText = progress.isEmpty ? summary : progress
                if rawStatus == "running",
                   let stalled = stalledGenByThread[tid],
                   stalled.generation == gen {
                    effectivePhase = "stalled"
                    if !stalled.summary.isEmpty {
                        statusText = stalled.summary
                    } else if statusText.isEmpty {
                        statusText = "超过 15 分钟无进展，点击直达查看"
                    }
                } else if rawStatus == "waiting_user" {
                    effectivePhase = "waiting_user"
                    if statusText.isEmpty {
                        statusText = "等你确认后继续推进"
                    }
                }

                guard ["waiting_user", "stalled", "running", "stopping", "queued", "waiting"].contains(effectivePhase) else {
                    continue
                }
                let normTitle = title.lowercased()
                if !normTitle.isEmpty { seenNormalizedTitles.insert(normTitle) }
                unified.append(HKCurtainTask(
                    id: "task-thread-\(tid)",
                    taskID: nil,
                    threadID: tid,
                    activeMessageID: amid,
                    generation: gen,
                    isTaskThread: true,
                    kindLabel: specLabel.isEmpty ? "小夏" : specLabel,
                    title: title.isEmpty ? "后台任务" : title,
                    phase: effectivePhase,
                    statusText: statusText,
                    deliverablesCount: delivCount,
                    planBadge: planBadge,
                    taskSource: taskSource,
                    stoppable: stoppable,
                    stopping: stopping
                ))
            }
        }

        // 4) 合并旧侧栏非任务线程的后台事项（严格按 thread_id / id / title 去重，杜绝重复展示）
        if let sObj = sideRes.obj {
            tasksSampledAt = (sObj["tasks_sampled_at"] as? String) ?? ""
            let rawSide = (sObj["tasks"] as? [[String: Any]]) ?? []
            let activeSidePhases: Set<String> = ["running", "queued", "stopping", "waiting", "waiting_user"]
            for row in rawSide {
                let phase = ((row["phase"] as? String) ?? "").lowercased()
                guard activeSidePhases.contains(phase) else { continue }
                let rowKind = ((row["kind"] as? String) ?? "").lowercased()
                if rowKind == "task_thread" || rowKind == "chat_task" { continue }
                let linkedTid = (row["task_thread_id"] as? NSNumber)?.intValue
                    ?? (row["thread_id"] as? NSNumber)?.intValue
                if let ltid = linkedTid, seenThreadIDs.contains(ltid) { continue }

                let rawID = (row["id"] as? String) ?? UUID().uuidString
                if rawID.hasPrefix("task:"), let suffixTid = Int(rawID.dropFirst(5)), seenThreadIDs.contains(suffixTid) {
                    continue
                }
                let title = ((row["title"] as? String) ?? "执行中").trimmingCharacters(in: .whitespacesAndNewlines)
                if !title.isEmpty && seenNormalizedTitles.contains(title.lowercased()) {
                    continue
                }
                unified.append(HKCurtainTask(
                    id: "side-\(rawID)",
                    taskID: (row["task_id"] as? NSNumber)?.intValue,
                    threadID: linkedTid ?? mainThreadID,
                    activeMessageID: nil,
                    generation: 0,
                    isTaskThread: false,
                    kindLabel: (row["kind_label"] as? String) ?? "后台任务",
                    title: title.isEmpty ? "执行中" : title,
                    phase: phase,
                    statusText: (row["status_text"] as? String) ?? "",
                    deliverablesCount: 0,
                    planBadge: "",
                    taskSource: "user",
                    stoppable: (row["stoppable"] as? Bool) ?? false,
                    stopping: (row["stopping"] as? Bool) ?? (phase == "stopping")
                ))
            }
        }

        // 5) 严格按优先级排序：waiting_user -> stalled -> running/stopping -> queued/waiting
        func sortRank(_ phase: String) -> Int {
            switch phase {
            case "waiting_user": return 0
            case "stalled": return 1
            case "running", "stopping": return 2
            default: return 3
            }
        }
        unified.sort { a, b in
            let ra = sortRank(a.phase)
            let rb = sortRank(b.phase)
            if ra != rb { return ra < rb }
            if a.isTaskThread != b.isTaskThread { return a.isTaskThread }
            return (a.threadID ?? 0) > (b.threadID ?? 0)
        }

        activeTasks = unified
        attentionTaskCount = unified.filter { $0.needsAttention }.count

        // 6) 分级克制提醒（D8）：仅 waiting_user / stalled 发 1 条静默本地通知，普通 done 绝不弹窗打断
        evaluateTieredTaskAlerts(tasks: unified, receipts: parsedReceipts)
    }

    private func fetchJSONObject(path: String) async -> (obj: [String: Any]?, unauthorized: Bool) {
        guard let req = HakoniwaAPIClient.shared.makeRequest(path: path, method: "GET", timeout: 12),
              let (data, http) = try? await HakoniwaAPIClient.shared.data(for: req) else {
            return (nil, false)
        }
        if http.statusCode == 401 || http.statusCode == 403 {
            return (nil, true)
        }
        guard http.statusCode == 200,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return (nil, false)
        }
        return (obj, false)
    }

    private func evaluateTieredTaskAlerts(tasks: [HKCurtainTask], receipts: [HKCurtainTaskReceipt]) {
        // 首次启动拉取时把历史停滞回执登记进已提醒集合，避免每次重开 App 弹出一堆旧通知
        if !hasSeededAlertKeys {
            hasSeededAlertKeys = true
            for r in receipts where r.receiptKind == "stalled" {
                notifiedAlertKeys.insert("stalled:\(r.taskThreadID):\(r.generation)")
            }
            for t in tasks where t.isTaskThread && t.needsAttention {
                if let tid = t.threadID {
                    notifiedAlertKeys.insert("\(t.phase):\(tid):\(t.generation)")
                }
            }
            return
        }

        let quietNow = dndActive || quietActive || silentDeliveryActive
        for task in tasks where task.isTaskThread && task.needsAttention {
            guard let tid = task.threadID else { continue }
            let key = "\(task.phase):\(tid):\(task.generation)"
            guard !notifiedAlertKeys.contains(key) else { continue }
            notifiedAlertKeys.insert(key)
            // 遵守免打扰 / 静默窗口：仍记入已处理集合（防解除 DND 后轰炸），仅刘海耳翼静默标示
            if quietNow { continue }
            let isStalled = task.phase == "stalled"
            postQuietTaskNotification(
                identifier: key,
                threadID: tid,
                title: isStalled ? "小夏任务停滞待处理" : "小夏任务等你确认",
                subtitle: "\(task.kindLabel) · \(task.title)",
                body: task.statusText.isEmpty
                    ? (isStalled ? "后台超过 15 分钟无进展，点此直达任务查看" : "需要你确认一步后继续，点此直达任务")
                    : task.statusText
            )
        }
    }

    private func postQuietTaskNotification(
        identifier: String,
        threadID: Int,
        title: String,
        subtitle: String,
        body: String
    ) {
        let center = UNUserNotificationCenter.current()
        center.getNotificationSettings { settings in
            let deliver = {
                let content = UNMutableNotificationContent()
                content.title = title
                content.subtitle = subtitle
                content.body = body
                content.sound = nil
                content.userInfo = ["task_thread_id": threadID]
                let req = UNNotificationRequest(identifier: identifier, content: content, trigger: nil)
                center.add(req, withCompletionHandler: nil)
            }
            switch settings.authorizationStatus {
            case .authorized, .provisional:
                deliver()
            case .notDetermined:
                center.requestAuthorization(options: [.alert]) { granted, _ in
                    if granted { deliver() }
                }
            default:
                break
            }
        }
    }

    func stopBackgroundTask(_ task: HKCurtainTask) {
        if task.isTaskThread, let tid = task.threadID {
            Task { [weak self] in
                guard let self else { return }
                var body: [String: Any] = [:]
                if let amid = task.activeMessageID, amid > 0 {
                    body["message_id"] = amid
                }
                guard let req = HakoniwaAPIClient.shared.makeRequest(
                    path: "api/chat/tasks/\(tid)/stop",
                    method: "POST",
                    jsonBody: body,
                    timeout: 12
                ) else { return }
                do {
                    let (data, http) = try await HakoniwaAPIClient.shared.data(for: req)
                    let obj = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
                    let detail = (obj["detail"] as? String) ?? (obj["error"] as? String) ?? ""
                    if http.statusCode == 200 {
                        self.statusNotice = detail.isEmpty ? "任务已停止" : detail
                    } else if http.statusCode == 202 {
                        self.statusNotice = detail.isEmpty ? "已发出停止指令，等待安全停下…" : detail
                    } else if http.statusCode == 409 {
                        self.statusNotice = detail.isEmpty ? "任务已进入新状态，已刷新" : detail
                    } else {
                        self.statusNotice = detail.isEmpty ? "任务未能停止（HTTP \(http.statusCode)）" : detail
                    }
                    await self.refreshMainThreadAndSideTasks()
                } catch {
                    self.statusNotice = "停止任务网络失败"
                }
            }
            return
        }

        guard task.stoppable, let taskID = task.taskID, let threadID = task.threadID ?? mainThreadID else { return }
        Task { [weak self] in
            guard let self else { return }
            guard let req = HakoniwaAPIClient.shared.makeRequest(
                path: "api/chat/background-tasks/\(taskID)/stop",
                method: "POST",
                jsonBody: ["thread_id": threadID],
                timeout: 12
            ) else { return }
            do {
                let (data, http) = try await HakoniwaAPIClient.shared.data(for: req)
                let obj = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
                let detail = (obj["detail"] as? String) ?? (obj["error"] as? String) ?? ""
                if http.statusCode == 200 {
                    self.statusNotice = detail.isEmpty ? "后台任务已停止" : detail
                } else if http.statusCode == 202 {
                    self.statusNotice = detail.isEmpty ? "已记录停止请求，等待后台回执…" : detail
                } else {
                    self.statusNotice = detail.isEmpty ? "任务未能停止（HTTP \(http.statusCode)）" : detail
                }
                await self.refreshMainThreadAndSideTasks()
            } catch {
                self.statusNotice = "停止后台任务网络失败"
            }
        }
    }

    // MARK: - 待决定预览（GET /api/space/decide）

    func refreshDecideSummary() async {
        guard let req = HakoniwaAPIClient.shared.makeRequest(path: "api/space/decide", method: "GET", timeout: 12),
              let (data, http) = try? await HakoniwaAPIClient.shared.data(for: req),
              http.statusCode == 200,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }

        var count = 0
        var topTitle = ""

        if let promises = obj["promises"] as? [[String: Any]] {
            for p in promises {
                if (p["direction"] as? String) == "对方答应的" { continue }
                count += 1
                if topTitle.isEmpty {
                    topTitle = (p["title"] as? String) ?? (p["summary"] as? String) ?? ""
                }
            }
        }
        if let pending = obj["pending"] as? [[String: Any]] {
            for item in pending {
                count += 1
                if topTitle.isEmpty {
                    topTitle = (item["title"] as? String) ?? (item["summary"] as? String) ?? (item["question"] as? String) ?? ""
                }
            }
        }
        decisionPreview = HKCurtainDecisionPreview(count: count, topTitle: topTitle)
    }

    // MARK: - 专注免打扰（Phase 3 /api/proactivity/policy + 单调版本守卫 + 409 字段差异检查）

    func refreshPolicy() async {
        guard let req = HakoniwaAPIClient.shared.makeRequest(path: "api/proactivity/policy", method: "GET", timeout: 12),
              let (data, http) = try? await HakoniwaAPIClient.shared.data(for: req) else { return }
        if http.statusCode == 401 || http.statusCode == 403 {
            unauthorized = true
            return
        }
        guard http.statusCode == 200,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let policy = obj["policy"] as? [String: Any] else { return }
        unauthorized = false
        applyPolicyPayload(policy)
    }

    func setDND(minutes: Int) async {
        guard !dndBusy else { return }
        dndBusy = true
        defer { dndBusy = false }

        if policyVersion < 1 {
            await refreshPolicy()
        }
        let originalDndUntil = lastDndUntilRaw
        let ver = max(1, policyVersion)
        let firstOutcome = await putDND(minutes: minutes, expectedVersion: ver)
        if firstOutcome == .conflict {
            // 若其他设备修改的正是 dnd_until，尊重远端最新状态不盲目覆盖；仅当其他无关字段变更导致冲突时重试一次
            if lastDndUntilRaw != originalDndUntil {
                statusNotice = "另一台设备刚修改了免打扰，已保留最新状态"
                return
            }
            let retryVer = max(1, policyVersion)
            _ = await putDND(minutes: minutes, expectedVersion: retryVer)
        }
    }

    private enum PutDNDOutcome { case ok, conflict, failed }

    private func putDND(minutes: Int, expectedVersion: Int) async -> PutDNDOutcome {
        var payload: [String: Any] = ["expected_version": expectedVersion]
        if minutes <= 0 {
            payload["dnd_until"] = NSNull()
        } else {
            let until = Date().addingTimeInterval(TimeInterval(minutes * 60))
            let fmt = ISO8601DateFormatter()
            fmt.formatOptions = [.withInternetDateTime]
            payload["dnd_until"] = fmt.string(from: until)
        }
        guard let req = HakoniwaAPIClient.shared.makeRequest(
            path: "api/proactivity/policy",
            method: "PUT",
            jsonBody: payload,
            timeout: 12
        ) else { return .failed }

        do {
            let (data, http) = try await HakoniwaAPIClient.shared.data(for: req)
            let obj = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
            if let policy = obj["policy"] as? [String: Any] {
                applyPolicyPayload(policy, force: true)
            }
            if http.statusCode == 200 {
                statusNotice = minutes > 0 ? "已开启免打扰 \(minutes) 分钟" : "已恢复主动提醒"
                return .ok
            }
            if http.statusCode == 409 {
                statusNotice = "其他设备刚更新过策略，已同步最新状态"
                return .conflict
            }
            statusNotice = (obj["detail"] as? String) ?? "更新免打扰失败（HTTP \(http.statusCode)）"
            return .failed
        } catch {
            statusNotice = "更新免打扰网络失败"
            return .failed
        }
    }

    var eventModeShortLabel: String {
        switch eventTasksMode {
        case "prepare": return "自动预备"
        case "observe": return "观察模式"
        default: return "预备暂停"
        }
    }

    func toggleEventTasksMode() async {
        guard !eventModeBusy else { return }
        eventModeBusy = true
        defer { eventModeBusy = false }
        if policyVersion < 1 {
            await refreshPolicy()
        }
        let next = (eventTasksMode == "prepare") ? "observe" : "prepare"
        let payload: [String: Any] = [
            "event_tasks_mode": next,
            "expected_version": max(1, policyVersion),
        ]
        guard let req = HakoniwaAPIClient.shared.makeRequest(
            path: "api/proactivity/policy",
            method: "PUT",
            jsonBody: payload,
            timeout: 12
        ) else { return }
        do {
            let (data, http) = try await HakoniwaAPIClient.shared.data(for: req)
            let obj = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
            if let policy = obj["policy"] as? [String: Any] {
                applyPolicyPayload(policy, force: true)
            }
            if http.statusCode == 200 {
                statusNotice = "已切至：\(eventModeShortLabel)"
            } else if http.statusCode == 409 {
                await refreshPolicy()
                statusNotice = "策略已同步最新状态"
            }
        } catch {
            statusNotice = "切换自动预备失败"
        }
    }

    private func applyPolicyPayload(_ policy: [String: Any], force: Bool = false) {
        if let v = (policy["version"] as? NSNumber)?.intValue, v >= 1 {
            if !force && v < policyVersion { return }
            policyVersion = v
        }
        if let rawMode = policy["event_tasks_mode"] as? String,
           ["off", "observe", "prepare"].contains(rawMode) {
            eventTasksMode = rawMode
        }
        lastDndUntilRaw = policy["dnd_until"] as? String
        dndActive = (policy["dnd_active"] as? Bool) ?? false
        quietActive = (policy["quiet_active"] as? Bool) ?? false
        silentDeliveryActive = (policy["silent_delivery_active"] as? Bool) ?? (dndActive || quietActive)

        if dndActive, let untilRaw = lastDndUntilRaw,
           let untilDate = ISO8601DateFormatter().date(from: untilRaw) {
            let remMin = max(1, Int(ceil(untilDate.timeIntervalSinceNow / 60.0)))
            dndShortLabel = remMin >= 60 ? "\(remMin / 60)h\(remMin % 60 > 0 ? "\(remMin % 60)m" : "")" : "\(remMin)m"
        } else {
            dndShortLabel = ""
        }
    }
}
