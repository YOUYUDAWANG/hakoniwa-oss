import Foundation
import SwiftUI

/// 二级空间真实接口拉取与目标归属校验（杜绝异步乱序串页）。
@MainActor
extension HakoniwaModel {
    /// 卷宗卡槽会复用；明确指向拍板项时，主聊沿用该项的身份和点按时看见的材料。
    func askAboutDeskCard(id: String, title: String, action: DeskActionPayload?, summary: String?,
                          prefill: String, access: DeskAccess) async {
        guard access == deskAccess else { return }
        guard let action, action.kind == "butler_item" || action.kind == "item",
              let itemID = action.itemId, itemID > 0 else {
            await askAboutSpace(.today, object: id, label: title, prefill: prefill)
            return
        }
        await askAboutSpace(.today, object: "item:\(itemID)", label: title, prefill: prefill,
                            focusSummary: summary, focusKind: "butler_item")
    }

    /// 带着具体条目上下文回到唯一主对话「虹夏」问她（先切稳主对话再落定上下文与预填词，绝不借旧旁聊中转丢草稿）。
    func askAboutSpace(
        _ space: MuseSpaceKind,
        object: String,
        label: String,
        prefill: String = "",
        kitSnapshot: Data? = nil,
        focusSubtitle: String? = nil,
        focusSummary: String? = nil,
        focusKind: String? = nil
    ) async {
        let access = deskAccess
        await openMainThread()
        let existing = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        let hasDraft = !existing.isEmpty || !pendingAttachments.isEmpty
        let isDecision = focusKind == "butler_item"
        if isDecision || pendingScope?.focusKind == "butler_item" {
            guard access == deskAccess, currentThread != nil, isInMainThread else { return }
            if hasDraft && (pendingScope?.area != space.scopeArea || pendingScope?.object != object) {
                showNotice("已保留原草稿，请先处理它再聊另一件事")
                return
            }
        }
        pendingScope = ChatScopeContext(
            area: space.scopeArea,
            object: object,
            label: label,
            kitSnapshot: kitSnapshot,
            focusKind: focusKind,
            focusSubtitle: focusSubtitle,
            focusSummary: focusSummary
        )
        guard !prefill.isEmpty, !(isDecision && hasDraft) else { return }
        if existing.isEmpty {
            draft = prefill
        } else if !existing.contains(prefill) {
            draft = existing + "\n" + prefill
        }
    }

    func showNotice(_ text: String) {
        actionNotice = text
        let captured = text
        Task { [weak self] in
            try? await Task.sleep(for: .seconds(3.2))
            if self?.actionNotice == captured {
                self?.actionNotice = nil
            }
        }
    }

    /// 主页动态小组件（与 Web 台面 desk_kit 共用同一份规格和 sanctuary_kv 双向状态）
    var deskKitWidgets: [SanctuaryCreation] {
        Array(sanctuaryCreations.filter { $0.placement == "desk" && $0.isDeskKit }.prefix(1))
    }

    // MARK: - 按需加载各轻空间数据

    func loadSpace(_ kind: MuseSpaceKind, force: Bool = false) async {
        guard owner else { return }
        let epoch = authEpoch
        switch kind {
        case .activity:
            await refreshDecideAndDesk()
        case .today:
            await refreshDecideAndDesk()
            if sanctuaryCreations.isEmpty || force {
                await loadSanctuary()
            }
            if let client { await refreshPulse(client, epoch: epoch, asOwner: true) }
            await refreshCalendarIfNeeded(force: force)
        case .economy:
            if observatory == nil || force {
                await loadObservatory(for: kind, force: force)
            }
        case .projects:
            async let obsTask: Void = loadObservatoryIfNeeded(for: .projects, force: force)
            async let t3Task: Void = loadT3OverviewIfNeeded(force: force)
            _ = await (obsTask, t3Task)
        case .review:
            await loadReviewSuite(date: reviewDate)
        case .mail:
            await loadMailbox(filter: mailFilter, account: mailAccount, query: mailQuery, fresh: force)
        case .sanctuary:
            if sanctuaryCreations.isEmpty || force {
                await loadSanctuary()
            }
            if let client { await refreshPulse(client, epoch: epoch, asOwner: true) }
        case .atelier:
            if atelierImages.isEmpty || force {
                await loadAtelier(force: force)
            }
        }
    }

    func loadAtelier(force: Bool = false) async {
        guard owner, let client else { return }
        let epoch = authEpoch
        spaceLoading.insert(.atelier)
        defer { spaceLoading.remove(.atelier) }
        do {
            let pair = try await client.getWithRaw("api/atelier/results?limit=60", as: AtelierResultsResponse.self, owner: true)
            guard epoch == authEpoch, owner else { return }
            atelierImages = pair.value.images
            snapshotCache.save(pair.raw, for: "atelier_results")
            spaceErrors[.atelier] = nil
        } catch {
            guard epoch == authEpoch, owner else { return }
            spaceErrors[.atelier] = error.localizedDescription
        }
    }

    func loadObservatoryIfNeeded(for kind: MuseSpaceKind, force: Bool = false) async {
        if observatory == nil || force {
            await loadObservatory(for: kind, force: force)
        }
    }

    func loadObservatory(for kind: MuseSpaceKind, force: Bool = false) async {
        guard owner, let client else { return }
        let epoch = authEpoch
        spaceLoading.insert(kind)
        defer { spaceLoading.remove(kind) }
        let path = force ? "api/observatory/snapshot?force=1" : "api/observatory/snapshot"
        do {
            let pair = try await client.getWithRaw(path, as: ObservatorySnapshot.self, owner: owner)
            guard epoch == authEpoch, owner else { return }
            observatory = pair.value
            snapshotCache.save(pair.raw, for: "observatory")
            spaceErrors[.economy] = nil
            spaceErrors[.projects] = nil
        } catch {
            guard epoch == authEpoch, owner else { return }
            spaceErrors[kind] = error.localizedDescription
        }
    }

    // MARK: - 全景日历 (/api/space/calendar)

    func refreshCalendarIfNeeded(force: Bool = false, today: String = HakoniwaModel.todayDateString()) async {
        // 跨日只让原来跟着「今天」的选择前进，不抢走用户特意查看的日期。
        if let previous = calendarSnapshot, previous.today != today {
            if calendarSelectedDate == previous.today {
                calendarSelectedDate = today
                calendarMonth = String(today.prefix(7))
            }
            calendarSnapshot = nil
        }
        if force || calendarSnapshot == nil || calendarSnapshot?.fromSnapshot == true {
            await loadCalendar()
        }
    }

    func loadCalendar(month: String? = nil, selected: String? = nil) async {
        guard owner, let client else { return }
        let epoch = authEpoch
        calendarGeneration += 1
        let generation = calendarGeneration
        let targetMonth = month ?? calendarMonth
        let targetSel = selected ?? calendarSelectedDate
        calendarMonth = targetMonth
        calendarSelectedDate = targetSel
        spaceLoading.insert(.today)
        defer { if calendarGeneration == generation { spaceLoading.remove(.today) } }
        let mEnc = targetMonth.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? targetMonth
        let sEnc = targetSel.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? targetSel
        do {
            let pair = try await client.getWithRaw("api/space/calendar?month=\(mEnc)&selected=\(sEnc)", as: PanoramicCalendarResponse.self, owner: true)
            guard epoch == authEpoch, owner, calendarGeneration == generation,
                  calendarMonth == targetMonth, calendarSelectedDate == targetSel else { return }
            guard pair.value.month == targetMonth, pair.value.selectedDate == targetSel,
                  pair.value.selectedDetail?.date == targetSel else { throw URLError(.cannotParseResponse) }
            calendarSnapshot = pair.value
            if targetMonth == String(Self.todayDateString().prefix(7)) {
                snapshotCache.save(pair.raw, for: "calendar_current")
            }
            spaceErrors[.today] = nil
        } catch {
            guard epoch == authEpoch, owner, calendarGeneration == generation else { return }
            if case let LifeFailure.http(code, _) = error, code == 401 || code == 403 {
                calendarSnapshot = nil
                snapshotCache.remove(for: "calendar_current")
            } else {
                calendarSnapshot?.fromSnapshot = true
            }
            spaceErrors[.today] = error.localizedDescription
        }
    }

    // MARK: - 复盘四工作台（日页 + 24h 总览 + 足迹 + 身心节律 + 录音）

    func loadReviewSuite(date: String, footprintDays: Int = 1, rhythmDays: Int = 14) async {
        guard owner, let client else { return }
        let dateChanged = (reviewDate != date)
        reviewDate = date
        reviewFootprintDays = footprintDays
        if dateChanged {
            dayPage = nil
            dailyReview = nil
            footprintsReview = nil
            reviewSessions = nil
        }
        spaceLoading.insert(.review)
        defer {
            if reviewDate == date {
                spaceLoading.remove(.review)
            }
        }
        let dEnc = date.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? date
        async let dpR = load { try await client.get("api/day-page?date=\(dEnc)", as: DayPageResponse.self, owner: true) }
        async let dailyR = load { try await client.get("api/space/review/daily?date=\(dEnc)", as: DailyReviewResponse.self, owner: true) }
        async let fpR = load { try await client.get("api/space/review/footprints?date=\(dEnc)&days=\(footprintDays)", as: FootprintsReviewResponse.self, owner: true) }
        async let rhR = load { try await client.get("api/space/review/rhythm?date=\(dEnc)&days=\(rhythmDays)", as: RhythmReviewResponse.self, owner: true) }
        async let sessR = load { try await client.get("api/space/review/sessions?date=\(dEnc)", as: ReviewSessionsResponse.self, owner: true) }

        let (dp, daily, fp, rh, sess) = await (dpR, dailyR, fpR, rhR, sessR)
        // 严格目标归属校验：只有仍是当前选中日期才落盘，彻底消除「今天标题下显示昨天日记」
        guard owner, reviewDate == date else { return }
        var errs: [String] = []
        switch dp {
        case let .success(val):
            dayPage = val
        case let .failure(err):
            dayPage = nil
            errs.append("日页：\(err.localizedDescription)")
        }
        switch daily {
        case let .success(v): dailyReview = v
        case let .failure(err):
            dailyReview = nil
            errs.append("一日总览：\(err.localizedDescription)")
        }
        switch fp {
        case let .success(v): footprintsReview = v
        case let .failure(err):
            footprintsReview = nil
            errs.append("足迹：\(err.localizedDescription)")
        }
        switch rh {
        case let .success(v): rhythmReview = v
        case let .failure(err):
            rhythmReview = nil
            errs.append("节律：\(err.localizedDescription)")
        }
        switch sess {
        case let .success(v): reviewSessions = v
        case let .failure(err):
            reviewSessions = nil
            errs.append("录音：\(err.localizedDescription)")
        }
        spaceErrors[.review] = errs.isEmpty ? nil : errs.joined(separator: " · ")
    }

    func loadReviewFootprints(date: String, days: Int) async {
        guard owner, let client else { return }
        reviewFootprintDays = days
        let dEnc = date.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? date
        do {
            let fp = try await client.get("api/space/review/footprints?date=\(dEnc)&days=\(days)", as: FootprintsReviewResponse.self, owner: true)
            guard owner, reviewDate == date, reviewFootprintDays == days else { return }
            footprintsReview = fp
            spaceErrors[.review] = nil
        } catch {
            guard reviewDate == date, reviewFootprintDays == days else { return }
            spaceErrors[.review] = "足迹读取失败：\(error.localizedDescription)"
        }
    }

    func fetchReviewSessionDetail(id: Int) async throws -> ReviewSessionDetail {
        guard owner, let client else { throw LifeFailure.notConfigured }
        let dEnc = reviewDate.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? reviewDate
        let env = try await client.get("api/space/review/sessions/\(id)?date=\(dEnc)", as: ReviewSessionDetailEnvelope.self, owner: true)
        return env.session
    }

    func shiftReviewDate(byDays delta: Int, footprintDays: Int? = nil) async {
        let fmt = DateFormatter()
        fmt.calendar = Calendar(identifier: .gregorian)
        fmt.locale = Locale(identifier: "en_US_POSIX")
        fmt.dateFormat = "yyyy-MM-dd"
        let base = fmt.date(from: reviewDate) ?? Date()
        guard let target = Calendar.current.date(byAdding: .day, value: delta, to: base) else { return }
        let today = Calendar.current.startOfDay(for: Date())
        let clamped = min(Calendar.current.startOfDay(for: target), today)
        await loadReviewSuite(date: fmt.string(from: clamped), footprintDays: footprintDays ?? reviewFootprintDays)
    }

    // MARK: - 邮箱（筛选 / 账号 / 搜信 / 分页）

    func loadMailbox(filter: String, account: String? = nil, query: String? = nil, fresh: Bool = false, appendPage: String? = nil) async {
        guard owner, let client else { return }
        let targetAccount = account ?? mailAccount
        let targetQuery = query ?? mailQuery
        mailFilter = filter
        mailAccount = targetAccount
        mailQuery = targetQuery
        spaceLoading.insert(.mail)
        defer {
            if mailFilter == filter && mailAccount == targetAccount && mailQuery == targetQuery {
                spaceLoading.remove(.mail)
            }
        }
        var parts: [String] = ["limit=40"]
        if targetAccount.isEmpty {
            parts.append("view=aggregate")
            let f = filter.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? "useful"
            parts.append("filter=\(f)")
        } else {
            let a = targetAccount.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? targetAccount
            parts.append("view=account")
            parts.append("account=\(a)")
        }
        let trimmedQ = targetQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedQ.isEmpty, let qEnc = trimmedQ.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            parts.append("q=\(qEnc)")
        }
        if fresh { parts.append("fresh=1") }
        if let page = appendPage, !page.isEmpty, let pEnc = page.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            parts.append("page=\(pEnc)")
        }
        let epoch = authEpoch
        do {
            let pair = try await client.getWithRaw("api/mailbox?\(parts.joined(separator: "&"))", as: MailboxListResponse.self, owner: true)
            let resp = pair.value
            guard epoch == authEpoch, owner, mailFilter == filter, mailAccount == targetAccount, mailQuery == targetQuery else { return }
            if appendPage != nil, var current = mailbox {
                let existing = Set(current.messages.map(\.id))
                current.messages.append(contentsOf: resp.messages.filter { !existing.contains($0.id) })
                current.nextPage = resp.nextPage
                mailbox = current
            } else {
                mailbox = resp
                if targetAccount.isEmpty && filter == "useful" && trimmedQ.isEmpty {
                    snapshotCache.save(pair.raw, for: "mailbox_default")
                }
            }
            spaceErrors[.mail] = resp.error
        } catch {
            guard mailFilter == filter && mailAccount == targetAccount && mailQuery == targetQuery else { return }
            spaceErrors[.mail] = error.localizedDescription
        }
    }

    func fetchMailDetail(id: String, account: String?) async throws -> MailboxMessageDetail {
        guard owner, let client else { throw LifeFailure.notConfigured }
        let encID = id.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? id
        var path = "api/mailbox/messages/\(encID)"
        if let account, !account.isEmpty,
           let encAcct = account.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) {
            path += "?account=\(encAcct)"
        }
        return try await client.get(path, as: MailboxMessageDetail.self, owner: true)
    }

    // MARK: - 底册下钻 (/api/cellar/sheet) 与工坊交付详情

    func fetchCellarSheet(kind: String, id: String) async throws -> CellarSheetResponse {
        guard owner, let client else { throw LifeFailure.notConfigured }
        let k = kind.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? kind
        let i = id.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? id
        return try await client.get("api/cellar/sheet?kind=\(k)&id=\(i)", as: CellarSheetResponse.self, owner: true)
    }

    func fetchDeliverableDetail(id: Int) async throws -> DeliverableDetailResponse {
        guard owner, let client else { throw LifeFailure.notConfigured }
        return try await client.get("api/dev/deliverables/\(id)/detail", as: DeliverableDetailResponse.self, owner: true)
    }

    // MARK: - 虹夏自留地与安全 KV 桥

    func loadSanctuary() async {
        guard owner, let client else { return }
        let epoch = authEpoch
        spaceLoading.insert(.sanctuary)
        defer { spaceLoading.remove(.sanctuary) }
        do {
            let pair = try await client.getWithRaw("api/sanctuary/creations?limit=60", as: [SanctuaryCreation].self, owner: true)
            guard epoch == authEpoch, owner else { return }
            sanctuaryCreations = pair.value
            snapshotCache.save(pair.raw, for: "sanctuary")
            spaceErrors[.sanctuary] = nil
        } catch {
            spaceErrors[.sanctuary] = error.localizedDescription
        }
    }

    func fetchSanctuaryDetail(slug: String, markSeen: Bool = true, previous: Bool = false) async throws -> SanctuaryCreation {
        guard owner, let client else { throw LifeFailure.notConfigured }
        let enc = slug.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? slug
        let suffix = previous ? "?preview=previous" : ""
        let item = try await client.get("api/sanctuary/creations/\(enc)\(suffix)", as: SanctuaryCreation.self, owner: true)
        guard (item.slug == slug || String(item.id) == slug), item.preview == previous else { throw URLError(.badServerResponse) }
        guard markSeen && !previous else { return item }
        try? await client.postVoid("api/sanctuary/creations/\(enc)/seen", json: [:], owner: true)
        if let idx = sanctuaryCreations.firstIndex(where: { $0.slug == slug }) {
            sanctuaryCreations[idx].seen = true
        }
        return item
    }

    func toggleSanctuaryHeart(slug: String) async {
        guard requireOwner(), let client else { return }
        guard let initialIdx = sanctuaryCreations.firstIndex(where: { $0.slug == slug }) else { return }
        let nextHeart = !sanctuaryCreations[initialIdx].heart
        sanctuaryCreations[initialIdx].heart = nextHeart
        let enc = slug.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? slug
        do {
            let updated = try await client.post("api/sanctuary/creations/\(enc)/heart",
                json: ["heart": nextHeart], as: SanctuaryCreation.self, owner: true)
            if let index = sanctuaryCreations.firstIndex(where: { $0.id == updated.id }) {
                sanctuaryCreations[index].shelfArea = updated.shelfArea
            }
            if workingCreation?.id == updated.id {
                workingCreation?.heart = updated.heart
                workingCreation?.shelfArea = updated.shelfArea
            }
        } catch {
            // 按 slug 重新定位回滚，避免异步刷新换序后误改另一件作品
            if let curIdx = sanctuaryCreations.firstIndex(where: { $0.slug == slug }) {
                sanctuaryCreations[curIdx].heart = !nextHeart
            }
            spaceErrors[.sanctuary] = error.localizedDescription
        }
    }

    func sanctuaryKvGet(slug: String, key: String) async -> String? {
        guard owner, let client else { return nil }
        struct KVResp: Decodable { var value: String? }
        let encS = slug.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? slug
        let encK = key.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? key
        return (try? await client.get("api/sanctuary/creations/\(encS)/kv/\(encK)", as: KVResp.self, owner: true))?.value
    }

    func sanctuaryKvSet(slug: String, key: String, value: String) async -> Bool {
        guard owner, let client else { return false }
        let encS = slug.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? slug
        let encK = key.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? key
        do {
            try await client.putVoid("api/sanctuary/creations/\(encS)/kv/\(encK)", json: ["value": value], owner: true)
            return true
        } catch {
            return false
        }
    }

    func revertSanctuary(slug: String) async throws -> SanctuaryCreation {
        guard owner, let client else { throw LifeFailure.notConfigured }
        let enc = slug.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? slug
        let updated = try await client.post("api/sanctuary/creations/\(enc)/revert", json: [:], as: SanctuaryCreation.self, owner: true)
        if let idx = sanctuaryCreations.firstIndex(where: { $0.slug == slug }) {
            sanctuaryCreations[idx] = updated
        }
        showNotice("已退回到上一版")
        return updated
    }
}
