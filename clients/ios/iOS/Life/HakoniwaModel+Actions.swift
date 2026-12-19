import AVFoundation
import Foundation
import SwiftUI
import UniformTypeIdentifiers

/// 全量原生写操作：日历增删改、经济记账/改账/删账、邮箱整理与写信/改草稿、拍板全品类、工坊丢弃、对话模型/反馈/密钥/搜话题/归档恢复。
@MainActor
extension HakoniwaModel {
    // MARK: - 主对话增强：模型列表 / 反馈 / 密钥卡 / 文档附件 / 搜话题 / 归档恢复

    // 仅取原话所在的历史页，不调用打开对话的逻辑（最新页会清未读）。
    func originalRequestText(for receipt: ChatMessage) async -> String? {
        guard owner, let client, let tid = currentThread?.id, let target = receipt.originalRequestID,
              receipt.threadId == nil || receipt.threadId == tid,
              messages.contains(where: { $0.id == receipt.id && $0.originalRequestID == target }) else { return nil }
        let epoch = authEpoch
        let generation = threadLoadGen
        let path = "api/chat/threads/\(tid)?limit=20&before_id=\(target + 1)"
        guard let page = try? await client.get(path, as: ChatThreadDetailResponse.self, owner: true),
              !Task.isCancelled, owner, authEpoch == epoch, self.client === client,
              currentThread?.id == tid, threadLoadGen == generation, page.thread.id == tid,
              messages.contains(where: { $0.id == receipt.id && $0.originalRequestID == target }),
              let original = page.messages.last, original.id == target, original.role == "user",
              original.threadId == nil || original.threadId == tid else { return nil }
        let content = original.parts.compactMap { $0.type == "text" ? $0.text : nil }.joined(separator: "\n")
        return content.isEmpty ? "原消息没有可显示的文字。" : content
    }

    func loadChatModels(force: Bool = false) async {
        guard owner, let client else { return }
        if loadingChatModels && !force { return }
        loadingChatModels = true
        chatModelsError = nil
        defer { loadingChatModels = false }
        do {
            let resp = try await client.get("api/chat/models", as: ChatModelsResponse.self, owner: true)
            var dedup: [String] = []
            for m in resp.models where !m.isEmpty && !dedup.contains(m) {
                dedup.append(m)
            }
            if !resp.defaultModel.isEmpty && !dedup.contains(resp.defaultModel) {
                dedup.insert(resp.defaultModel, at: 0)
            }
            let prevDefault = defaultModel
            availableModels = dedup
            defaultModel = resp.defaultModel
            defaultModelMeta = resp.defaultMeta
            chatModelsError = resp.error
            if selectedModel.isEmpty
                || (!dedup.isEmpty && !dedup.contains(selectedModel))
                || (!resp.defaultModel.isEmpty && (selectedModel == prevDefault || selectedModel.hasPrefix("slot/")) && resp.defaultModel != selectedModel) {
                selectedModel = resp.defaultModel
            }
        } catch {
            chatModelsError = "模型列表读取失败：\(error.localizedDescription)"
        }
    }

    func markMessage(_ messageID: Int, verdict: String) async {
        guard requireOwner(), let client else { return }
        do {
            try await client.putVoid("api/chat/messages/\(messageID)/mark", json: ["verdict": verdict], owner: true)
            if let idx = messages.firstIndex(where: { $0.id == messageID }) {
                messages[idx].mark = verdict.isEmpty ? nil : verdict
            }
            let label: String
            switch verdict {
            case "got": label = "已记下：懂你"
            case "missed": label = "已记下：这次没懂"
            case "dont": label = "已记下：以后少发这类"
            default: label = "已收回反馈"
            }
            showNotice(label)
        } catch {
            self.error = error.localizedDescription
        }
    }

    @discardableResult
    func submitChatSecret(messageID: Int, secretID: String, value: String) async -> Bool {
        let sid = secretID.trimmingCharacters(in: .whitespacesAndNewlines)
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard requireOwner(), !sid.isEmpty, !trimmed.isEmpty, let client, let tid = currentThread?.id else {
            if sid.isEmpty {
                error = "这张密钥卡缺少 secret_id，无法提交"
            }
            return false
        }
        error = nil
        consumeStream(
            client.streamChat("api/chat/messages/\(messageID)/secret", method: "POST", json: ["secret_id": sid, "value": trimmed], owner: true),
            initialThreadID: tid,
            initialAssistantID: nil
        )
        return true
    }

    func attachDocumentFile(url: URL, to selection: AttachmentTarget? = nil) async {
        let target = selection ?? attachmentTarget
        guard canAttach(to: target), let client else { return }
        let upload = beginAttachmentUpload(to: target)
        defer { endAttachmentUpload(upload) }
        let accessed = url.startAccessingSecurityScopedResource()
        defer { if accessed { url.stopAccessingSecurityScopedResource() } }
        do {
            let data = try Data(contentsOf: url)
            let name = url.lastPathComponent
            let ext = url.pathExtension.lowercased()
            let inferredMime = UTType(filenameExtension: ext)?.preferredMIMEType ?? "application/octet-stream"
            if inferredMime.hasPrefix("image/") && ext != "gif" {
                await attachImageData(data, filename: name, to: target)
                return
            }
            var thumb: UIImage?
            if inferredMime.hasPrefix("video/") {
                let asset = AVURLAsset(url: url)
                let gen = AVAssetImageGenerator(asset: asset)
                gen.appliesPreferredTrackTransform = true
                gen.maximumSize = CGSize(width: 240, height: 240)
                if let cg = try? await gen.image(at: .zero).image {
                    thumb = UIImage(cgImage: cg)
                }
            }
            let encoded = name.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? "file.bin"
            guard canAttach(to: target) else { return }
            let uploaded = try await client.uploadBinary("api/chat/files?name=\(encoded)", data: data, mime: inferredMime, owner: true)
            let finalMime = uploaded.mime.isEmpty ? inferredMime : uploaded.mime
            guard canAttach(to: target) else { return }
            addUploadedAttachment(
                PendingAttachment(
                    id: uploaded.id,
                    name: uploaded.name,
                    thumbnail: thumb,
                    isImage: finalMime.hasPrefix("image/"),
                    mime: finalMime
                ), to: target
            )
            if attachmentTarget == target { error = nil }
        } catch {
            guard canAttach(to: target) else { return }
            if attachmentTarget == target { self.error = error.localizedDescription }
            else { showNotice("另一话题的附件未能上传") }
        }
    }

    static func threadListPath(query: String, archived: Bool, after: ChatThreadSummary? = nil) -> String {
        var parts = URLComponents()
        var items = [URLQueryItem(name: "limit", value: archived ? "40" : "30")]
        if archived {
            items.append(URLQueryItem(name: "archived", value: "1"))
            if let after, let time = after.updatedAt {
                items.append(URLQueryItem(name: "before", value: time))
                items.append(URLQueryItem(name: "before_id", value: String(after.id)))
            }
        }
        let term = query.trimmingCharacters(in: .whitespacesAndNewlines)
        if !term.isEmpty { items.append(URLQueryItem(name: "q", value: term)) }
        parts.queryItems = items
        let encoded = (parts.percentEncodedQuery ?? "").replacingOccurrences(of: "+", with: "%2B")
        return "api/chat/threads?" + encoded
    }

    func searchThreads(query: String) async {
        guard owner, let client, !Task.isCancelled else { return }
        let epoch = authEpoch
        if query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            threadSearchResults = nil
            return
        }
        do {
            let path = Self.threadListPath(query: query, archived: false)
            let resp = try await client.get(path, as: ChatThreadsResponse.self, owner: true)
            guard !Task.isCancelled, epoch == authEpoch, owner, self.client === client else { return }
            threadSearchResults = resp.threads
        } catch {
            guard !Task.isCancelled, epoch == authEpoch, owner, self.client === client else { return }
            self.error = "搜索对话失败：\(error.localizedDescription)"
        }
    }

    func loadArchivedThreads(query: String, after cursor: ChatThreadSummary?) async throws -> ChatThreadSummary? {
        guard owner, let client, !Task.isCancelled else { throw CancellationError() }
        let epoch = authEpoch
        let path = Self.threadListPath(query: query, archived: true, after: cursor)
        let resp = try await client.get(path, as: ChatThreadsResponse.self, owner: true)
        guard !Task.isCancelled, epoch == authEpoch, owner, self.client === client else { throw CancellationError() }
        if cursor == nil { archivedThreads = [] }
        var seen = Set(archivedThreads.map(\.id))
        archivedThreads.append(contentsOf: resp.threads.filter { seen.insert($0.id).inserted })
        guard resp.more, let tail = resp.threads.last, tail.updatedAt != nil, tail.id != cursor?.id else { return nil }
        return tail
    }

    func unarchiveThread(_ threadID: Int) async {
        guard requireOwner(), let client else { return }
        do {
            let env = try await client.patch("api/chat/threads/\(threadID)", json: ["archived": false], as: ChatThreadEnvelope.self, owner: true)
            archivedThreads.removeAll { $0.id == threadID }
            if !threads.contains(where: { $0.id == threadID }) {
                threads.insert(env.thread, at: 0)
            }
            showNotice("已恢复话题")
        } catch {
            self.error = error.localizedDescription
        }
    }

    func resolveSpaceTarget(_ raw: String) -> MuseSpaceKind? {
        let low = raw.lowercased()
        let map: [(String, MuseSpaceKind)] = [
            ("atelier", .atelier), ("draw", .atelier), ("画桌", .atelier),
            ("decide", .activity), ("activity", .activity), ("desk", .today), ("today", .today), ("calendar", .today),
            ("economy", .economy), ("finance", .economy), ("mercari", .economy),
            ("review", .review), ("day", .review), ("footprint", .review),
            ("mail", .mail), ("mailbox", .mail),
            ("project", .projects), ("workshop", .projects),
            ("sanctuary", .sanctuary),
        ]
        return map.first(where: { low.contains($0.0) })?.1
    }

    func navigateToSpaceTarget(_ raw: String) {
        if let kind = resolveSpaceTarget(raw) {
            destination = .space(kind)
            Task { await loadSpace(kind) }
        }
    }

    /// 对话气泡内点 `去「…」看看`：原地拉起可下拉收起的空间半屏/大卡片抽屉，不切底栏、不把用户踢出当前对话。
    func openSpacePeekFromChat(_ raw: String) {
        guard let kind = resolveSpaceTarget(raw) else { return }
        activeChatSpacePeek = kind
        Task { await loadSpace(kind) }
    }

    // MARK: - 动态拍板补齐（来信待办 / 约定 / 画像 / 没看懂 / 丢弃交付 / 取消留回电脑）

    @discardableResult
    func markMailTodoDone(_ item: DecideMailTodoItem) async -> Bool {
        guard requireOwner(), let client else { return false }
        let ids = item.ids.isEmpty ? [item.id] : item.ids
        do {
            var body: [String: Any] = ["ids": ids]
            if ids.count > 1 { body["scope"] = "group" }
            struct Receipt: Decodable {
                let done: Int
                let unavailable: Int?
                let detail: String?
            }
            let receipt = try await client.post("api/mail/info/done", json: body, as: Receipt.self, owner: true)
            showNotice(receipt.detail ?? "本次标记 \(receipt.done) 封")
            await refreshDecideAndDesk()
            return receipt.done > 0 && (receipt.unavailable ?? 0) == 0
        } catch let LifeFailure.http(404, detail) {
            showNotice(detail.hasPrefix("{") ? "没有标记邮件，请核对最新待办" : detail)
            await refreshDecideAndDesk()
            return false
        } catch {
            self.error = error.localizedDescription
            return false
        }
    }

    @discardableResult
    func completePromise(_ id: Int) async -> Bool {
        guard requireOwner(), let client else { return false }
        do {
            try await client.postVoid("api/c/promises/\(id)", json: ["done": true], owner: true)
            showNotice("已记作做到")
            await refreshDecideAndDesk()
            return true
        } catch {
            self.error = error.localizedDescription
            return false
        }
    }

    func decidePortrait(_ id: Int, decision: PortraitDecision) async -> Bool {
        guard requireOwner(), let client, let body = decision.payload else { return false }
        let epoch = authEpoch
        do {
            try await client.postVoid("api/portrait/\(id)", json: body, owner: true)
            guard epoch == authEpoch, owner else { return false }
            // 写入已确认，即使刷新离线，也别让旧提案再次出现在待确认列表。
            decide?.portrait.removeAll { $0.id == id }
            snapshotCache.remove(for: "decide")
            showNotice("已更新她对你的理解")
            await refreshDecideAndDesk()
            return owner && epoch == authEpoch
        } catch {
            if epoch == authEpoch { self.error = error.localizedDescription }
            return false
        }
    }

    func markButlerItemUnclear(_ id: Int) async {
        guard requireOwner(), let client else { return }
        do {
            try await client.postVoid("api/butler/items/\(id)/unclear", json: [:], owner: true)
            showNotice("已让她换成人话重写")
            await refreshDecideAndDesk()
        } catch {
            self.error = error.localizedDescription
        }
    }

    @discardableResult
    func discardDeliverable(_ id: Int, reason: String = "手机端选了不要这份") async -> Bool {
        guard requireOwner(), let client else { return false }
        do {
            try await client.postVoid("api/dev/deliverables/\(id)/discard", json: ["reason": reason], owner: true)
            showNotice("已丢弃这份改动，线上不受影响")
            await refreshDecideAndDesk()
            return true
        } catch {
            self.error = error.localizedDescription
            return false
        }
    }

    func unpinDesktopCard(_ cardID: String) async {
        await setDesktopPin(cardID, pinned: false)
    }

    // MARK: - 日历日程增删改 (/api/space/calendar/events)

    func saveCalendarEvent(
        id: String? = nil,
        title: String,
        date: String,
        allDay: Bool,
        startTime: String,
        endTime: String,
        location: String,
        description: String
    ) async throws {
        guard owner, let client else { throw LifeFailure.notConfigured }
        var body: [String: Any] = [
            "title": title,
            "date": date,
            "end_date": date,
            "all_day": allDay,
            "location": location,
            "description": description,
            "sync_target": "auto",
        ]
        if !allDay {
            body["start_time"] = startTime
            if !endTime.isEmpty { body["end_time"] = endTime }
        }
        if let id, !id.isEmpty {
            body["id"] = id
            try await client.patchVoid("api/space/calendar/events", json: body, owner: true)
            showNotice("日程已更新")
        } else {
            try await client.postVoid("api/space/calendar/events", json: body, owner: true)
            showNotice("日程已记下")
        }
        await loadCalendar(month: String(date.prefix(7)), selected: date)
    }

    @discardableResult
    func deleteCalendarEvent(id: String) async -> Bool {
        guard requireOwner(), let client else { return false }
        let enc = id.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? id
        do {
            try await client.deleteVoid("api/space/calendar/events?id=\(enc)&scope=one", owner: true)
            showNotice("日程已删除")
            await loadCalendar(month: calendarMonth, selected: calendarSelectedDate)
            return true
        } catch {
            spaceErrors[.today] = error.localizedDescription
            return false
        }
    }

    // MARK: - 经济原生记账 / 小票识图 / 改账 / 删账 (/api/c/transactions)

    func parseReceiptImage(jpegData: Data, defaultBook: String, hint: String = "") async throws -> SharedReceiptDraft {
        guard owner, let client else { throw LifeFailure.notConfigured }
        let payload: [String: Any] = [
            "image_base64": jpegData.base64EncodedString(),
            "default_book": defaultBook,
            "hint": hint,
        ]
        return try await client.post("api/finance/parse-receipt", json: payload, as: SharedReceiptEnvelope.self, owner: true).draft
    }

    func saveTransaction(
        id: String? = nil,
        book: String,
        merchant: String,
        amount: Double,
        currency: String,
        direction: String,
        category: String,
        onDate: String,
        note: String,
        voidReason: String = ""
    ) async throws {
        guard owner, let client else { throw LifeFailure.notConfigured }
        let payload: [String: Any] = [
            "book": book,
            "merchant": merchant,
            "amount": amount,
            "currency": currency,
            "direction": direction,
            "category": category,
            "on_date": onDate,
            "note": note,
            "void_reason": voidReason,
        ]
        if let id, !id.isEmpty, Int(id) != nil {
            try await client.postVoid("api/c/transactions/\(id)", json: payload, owner: true)
            showNotice("账目已修改")
        } else {
            try await client.postVoid("api/c/transactions", json: payload, owner: true)
            showNotice("已记入「\(book)」")
        }
        await loadObservatory(for: .economy, force: true)
    }

    func deleteTransaction(id: String) async throws {
        guard owner, let client else { throw LifeFailure.notConfigured }
        try await client.postVoid("api/c/transactions/\(id)/delete", json: [:], owner: true)
        showNotice("记录已删除")
        await loadObservatory(for: .economy, force: true)
    }

    // MARK: - 邮箱整理 / 写信 / 直接回信 / 改草稿后发

    @discardableResult
    func mailboxChange(id: String, account: String?, action: String) async -> Bool {
        guard requireOwner(), let client else { return false }
        let encID = id.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? id
        var path = "api/mailbox/messages/\(encID)/\(action)"
        if let account, !account.isEmpty,
           let encAcct = account.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            path += "?account=\(encAcct)"
        }
        do {
            try await client.postVoid(path, json: [:], owner: true)
            spaceErrors[.mail] = nil
            if action == "archive" || action == "trash" {
                mailbox?.messages.removeAll { $0.id == id }
                showNotice(action == "archive" ? "已归档" : "已移入废纸篓")
            } else if action == "read" || action == "unread" {
                if let idx = mailbox?.messages.firstIndex(where: { $0.id == id }) {
                    mailbox?.messages[idx].unread = (action == "unread")
                }
            }
            return true
        } catch {
            spaceErrors[.mail] = error.localizedDescription
            return false
        }
    }

    func composeAndSendMail(to: [String], cc: [String] = [], subject: String, body: String, replyTo: String? = nil, account: String? = nil) async throws {
        guard owner, let client else { throw LifeFailure.notConfigured }
        var payload: [String: Any] = [
            "to": to,
            "cc": cc,
            "subject": subject,
            "body": body,
            "send": true,
        ]
        if let replyTo, !replyTo.isEmpty { payload["reply_to"] = replyTo }
        if let account, !account.isEmpty { payload["account"] = account }
        try await client.postVoid("api/mailbox/outbox", json: payload, owner: true)
        showNotice("邮件已发出")
        await loadMailbox(filter: mailFilter, account: mailAccount, query: mailQuery, fresh: true)
    }

    @discardableResult
    func sendOutboxDraft(_ id: Int, editedTo: [String]? = nil, editedSubject: String? = nil, editedBody: String? = nil) async -> Bool {
        guard requireOwner(), let client else { return false }
        var body: [String: Any] = [:]
        if let editedTo { body["to"] = editedTo }
        if let editedSubject { body["subject"] = editedSubject }
        if let editedBody { body["body"] = editedBody }
        do {
            try await client.postVoid("api/mailbox/outbox/\(id)/send", json: body, owner: true)
            error = nil
            showNotice("信件已发送")
            await refreshDecideAndDesk()
            return true
        } catch {
            self.error = error.localizedDescription
            return false
        }
    }

    // MARK: - 手表短语音混合转写、贴身感知回传与地理围栏离场提醒

    /// 优先用 iPhone 苹果原生中文+专属热词极速转写（0.3-0.8s，不排队），失败或空文本时自动降级走箱庭自建多语引擎兜底。
    func transcribeWatchAudio(_ fileURL: URL) async -> String? {
        if let local = await VoiceDictationEngine.shared.transcribeAudioFile(fileURL), !local.isEmpty {
            return local
        }
        guard owner, let client, let data = try? Data(contentsOf: fileURL), !data.isEmpty else {
            return nil
        }
        struct TranscribeReply: Decodable {
            let ok: Bool?
            let text: String?
        }
        if let resp = try? await client.postBinary(
            "api/chat/transcribe?name=watch.m4a",
            data: data,
            mime: "audio/mp4",
            as: TranscribeReply.self,
            owner: true
        ) {
            let trimmed = resp.text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            if !trimmed.isEmpty { return trimmed }
        }
        return nil
    }

    /// 将手表实时心率/HRV/步数/动静状态/环境噪声回传箱庭 `/api/ingest`，供久坐疲劳关怀、吵闹静音门与防熬夜触发。
    func relayWatchSensorToBackend(_ snap: WatchSensorSnapshot) async {
        guard let api = APIClient.saved() else { return }
        struct SensorPayload: Encodable {
            let heart_rate: Int?
            let hrv_ms: Int?
            let steps_today: Int?
            let activity_state: String
            let ambient_db: Int?
            let captured_at: Double
        }
        struct SensorEnvelope: Encodable {
            let source: String
            let kind: String
            let urgency: String
            let payload: SensorPayload
        }
        let env = SensorEnvelope(
            source: "iphone",
            kind: "watch_sensor",
            urgency: "quiet",
            payload: SensorPayload(
                heart_rate: snap.heartRate,
                hrv_ms: snap.hrvMs,
                steps_today: snap.stepsToday,
                activity_state: snap.activityState,
                ambient_db: snap.ambientDb,
                captured_at: snap.capturedAt
            )
        )
        _ = try? await api.post("api/ingest", env)
    }

    func leavingHomeReminder(rainHint: String?, at date: Date) -> String? {
        var cues: [String] = []
        if let rain = rainHint, !rain.isEmpty {
            cues.append("\(rain)，出门别忘带伞")
        }
        if spaceDesk?.fromSnapshot != true, let lead = visibleLeadCompass?.title, !lead.isEmpty {
            cues.append("今天挂念：\(lead)")
        } else {
            let snapshot = deskWidgetSnapshot
            if snapshot.scheduleNote(at: date) == nil, let title = snapshot.nextScheduleTitle, !title.isEmpty {
                cues.append("下一项：\(title)")
            }
        }
        return cues.isEmpty ? nil : cues.joined(separator: "；")
    }

    /// 离开「家」或「研究室」地理围栏时的无感贴心提醒（同地点 15 分钟防抖）。
    func handleGeofenceTransition(placeName: String, entered: Bool) async {
        guard !entered else { return }
        let key = "hibi.geofence.lastNudge.\(placeName)"
        let now = Date().timeIntervalSince1970
        let last = UserDefaults.standard.double(forKey: key)
        guard now - last >= 15 * 60 else { return }
        UserDefaults.standard.set(now, forKey: key)

        if placeName.contains("家") {
            let weather = await WeatherBriefService.shared.refreshIfNeeded()
            // 等天气时可能改期、过期或切换来源；用返回时的快照和时钟。
            guard let body = leavingHomeReminder(rainHint: weather?.rainHint, at: .now) else { return }
            ActionableNotificationManager.shared.notifyGentleReminder(
                id: "gf-leave-home-\(Int(now))",
                title: "箱庭 · 出门小提醒",
                body: body
            )
        } else if placeName.contains("研究") || placeName.lowercased().contains("lab") {
            ActionableNotificationManager.shared.notifyGentleReminder(
                id: "gf-leave-lab-\(Int(now))",
                title: "箱庭",
                body: "刚离开\(placeName)，有想记下的讨论要点随时抬腕说一句就行。"
            )
        }
    }

    /// 通知栏 / 锁屏原生交互动作（Face ID 解锁后直接后台执行，无需切进 App）。
    func handleNotificationAction(_ payload: NotificationActionPayload) async -> Bool {
        await ensureConnectedForBackground(server: AppModel.shared.server, key: AppModel.shared.apiKey)
        guard owner, let client else { return false }

        do {
            switch payload.actionID {
            case ActionableNotificationManager.chatReplyAction:
                let clean = (payload.userText ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                guard !clean.isEmpty else { return false }
                let path: String
                if let tid = payload.chatThreadID, tid > 0 {
                    path = "api/chat/threads/\(tid)/messages"
                } else if let mainID = mainThread?.id, mainID > 0 {
                    path = "api/chat/threads/\(mainID)/messages"
                } else {
                    path = "api/chat/bubble"
                }
                let stream = client.streamChat(path, method: "POST", json: ["text": clean], owner: true)
                for try await _ in stream {
                    break
                }
                return true

            case ActionableNotificationManager.acceptAction:
                guard let idStr = payload.decisionID, let iid = Int(idStr) else { return false }
                try await client.postVoid("api/butler/items/\(iid)/decide", json: ["decision": "accept"], owner: true)
                await refreshDecideAndDesk()
                return true

            case ActionableNotificationManager.deferAction:
                guard let idStr = payload.decisionID, let iid = Int(idStr) else { return false }
                try await client.postVoid("api/butler/items/\(iid)/decide", json: ["decision": "later"], owner: true)
                await refreshDecideAndDesk()
                return true

            case ActionableNotificationManager.rejectAction:
                guard let idStr = payload.decisionID, let iid = Int(idStr) else { return false }
                try await client.postVoid("api/butler/items/\(iid)/decide", json: ["decision": "reject"], owner: true)
                await refreshDecideAndDesk()
                return true

            case ActionableNotificationManager.inquireReplyAction:
                let clean = (payload.userText ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                guard !clean.isEmpty, let idStr = payload.decisionID, let iid = Int(idStr) else { return false }
                try await client.postVoid("api/butler/items/\(iid)/reply", json: ["answer": clean], owner: true)
                await refreshDecideAndDesk()
                return true

            case ActionableNotificationManager.t3ApproveAction, ActionableNotificationManager.t3DeclineAction,
                 ActionableNotificationManager.t3ReplyAction:
                let epoch = authEpoch
                do {
                    let command = try payload.t3Submission()
                    try await client.postVoid(command.path, json: command.body, owner: true)
                } catch {
                    if owner, epoch == authEpoch, payload.actionID == ActionableNotificationManager.t3ReplyAction,
                       let text = payload.userText, let thread = payload.t3ThreadID, !thread.isEmpty,
                       let env = payload.t3EnvID, !env.isEmpty {
                        let key = T3ReplyDraft.Key(environment: env, thread: thread, epoch: epoch)
                        t3DraftsByThread[key, default: .init()].keepAnswer(text, after: error)
                    }
                    return false
                }
                await loadT3Overview(force: true)
                return true

            case ActionableNotificationManager.t3SettleAction:
                guard let tid = payload.t3ThreadID, !tid.isEmpty else { return false }
                let encTid = T3WorkbenchURLBuilder.encodeSegment(tid)
                var body: [String: Any] = ["action": "settle"]
                if let env = payload.t3EnvID, !env.isEmpty { body["environment_id"] = env }
                try await client.postVoid("api/t3/threads/\(encTid)/organize", json: body, owner: true)
                await loadT3Overview(force: true)
                return true

            default:
                return false
            }
        } catch {
            return false
        }
    }
}
