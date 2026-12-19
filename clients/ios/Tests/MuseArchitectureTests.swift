import SwiftUI
import UIKit
import WebKit
import XCTest
@testable import Hibi

final class MuseArchitectureTests: XCTestCase {
    @MainActor
    func testWidgetScheduleKeepsDatesAndCoverage() throws {
        let model = HakoniwaModel(appearanceMode: .light)
        let calendar = Calendar.current
        let midnight = try XCTUnwrap(calendar.dateInterval(of: .day, for: Date())?.end)
        let now = midnight.addingTimeInterval(-180)
        let start = midnight.addingTimeInterval(8.5 * 3600)
        let end = start.addingTimeInterval(3600)
        let iso = ISO8601DateFormatter()
        func snapshot(_ source: String, cached: Bool = false, empty: Bool = false, local: Bool = false) throws -> SharedDeskWidgetSnapshot {
            let row = empty ? "" : #"{"id":"s","title":"合成日程","start_at":"\#(iso.string(from: start))","end_at":"\#(iso.string(from: end))","all_day":false,"is_local":\#(local)}"#
            let data = Data(#"{"calendar_source":"\#(source)","upcoming_schedule":[\#(row)]}"#.utf8)
            let pulse = try LifeJSON.decode(CompanionPulse.self, from: data)
            model.companionPulse = cached ? pulse.cached(hasSession: true) : pulse
            var snap = model.deskWidgetSnapshot
            snap.updatedAt = now
            return try JSONDecoder().decode(SharedDeskWidgetSnapshot.self, from: JSONEncoder().encode(snap))
        }
        let fresh = try snapshot("current")
        let entries = SpaceDeskTimelineProvider.entries(snapshot: fresh, now: now)
        XCTAssertEqual(entries.map(\.date), [now, midnight, end])
        XCTAssertEqual(entries.map(\.scheduleTime), ["明天 08:30", "08:30", nil])
        XCTAssertNotNil(entries.last?.scheduleNote)
        for old in try [snapshot("unknown"), snapshot("stale"), snapshot("current", cached: true),
                        snapshot("unknown", empty: true), snapshot("current", cached: true, empty: true)] {
            let entry = SpaceDeskEntry(date: now, snapshot: old)
            XCTAssertNil(entry.scheduleTime)
            XCTAssertNotNil(entry.scheduleNote)
            XCTAssertFalse(fresh.hasSameContent(as: old))
        }
        XCTAssertEqual(SpaceDeskEntry(date: now, snapshot: try snapshot("unknown", local: true)).scheduleTime, "明天 08:30")
        // 真正渲染聊天空态，过期/离线时换掉旧标题不能再改变画面。
        func chat(_ snap: SharedDeskWidgetSnapshot, at date: Date) throws -> Data {
            let renderer = ImageRenderer(content: EmptyChatSchedule(snapshot: snap, date: date))
            return try XCTUnwrap(renderer.uiImage?.pngData())
        }
        var renamed = fresh
        renamed.nextScheduleTitle = "不同标题"
        XCTAssertNotEqual(try chat(fresh, at: now), try chat(renamed, at: now))
        XCTAssertNotEqual(try chat(fresh, at: now), try chat(fresh, at: midnight))
        XCTAssertEqual(try chat(fresh, at: end), try chat(renamed, at: end))
        XCTAssertEqual(try chat(fresh, at: now), try chat(snapshot("unknown", local: true), at: now))
        for old in try [snapshot("unknown"), snapshot("stale"), snapshot("current", cached: true)] {
            var other = old
            other.nextScheduleTitle = renamed.nextScheduleTitle
            XCTAssertEqual(try chat(old, at: now), try chat(other, at: now))
            XCTAssertNotEqual(try chat(old, at: now), try chat(fresh, at: now))
        }
        let empty = try snapshot("current", empty: true)
        XCTAssertNil(SpaceDeskEntry(date: now, snapshot: empty).scheduleNote)
        XCTAssertNotNil(SpaceDeskEntry(date: midnight, snapshot: empty).scheduleNote)
        let legacy = try JSONDecoder().decode(SharedDeskWidgetSnapshot.self, from: Data(
            #"{"nextScheduleTime":"明天 08:30","nextScheduleTitle":"合成","pendingCount":0,"updatedAt":123}"#.utf8))
        XCTAssertNotNil(SpaceDeskEntry(date: now, snapshot: legacy).scheduleNote)
    }

    @MainActor
    func testCalendarColdStartAndSourceBoundaries() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let cache = LocalSnapshotCache(directory: dir)
        defer { try? FileManager.default.removeItem(at: dir) }
        let model = HakoniwaModel(snapshotCache: cache, appearanceMode: .light)
        let today = model.calendarSelectedDate
        let month = model.calendarMonth
        func payload(_ day: String, selected: String, google: String) -> Data {
            Data(#"""
            {"today":"\#(day)","month":"\#(month)","selected_date":"\#(selected)",
             "sync":{"google":\#(google)},
             "selected_detail":{"date":"\#(selected)","events":[],"markers":[
               {"kind":"subscription","title":"星舟 续费","subtitle":"代码","amount_text":"¥10"},
               {"kind":"subscription","title":"星舟 续费","subtitle":"备份 · ¥20","amount_text":"¥20"}]}}
            """#.utf8)
        }
        let offline = #"{"connected":false,"accounts":[{"calendar":true}]}"#
        for input in [payload("2001-01-01", selected: today, google: offline),
                      payload(today, selected: "2001-01-01", google: offline)] {
            cache.save(input, for: "calendar_current")
            model.hydrateFromCache(hasSession: true)
            XCTAssertNil(model.calendarSnapshot)
        }
        let unknown = payload(today, selected: today, google: offline)
        cache.save(unknown, for: "calendar_current")
        model.hydrateFromCache(hasSession: true)
        let cached = try XCTUnwrap(model.calendarSnapshot)
        XCTAssertTrue(cached.fromSnapshot)
        XCTAssertEqual(cached.sourceNote, "上次日历，尚未刷新")
        let live = try LifeJSON.decode(PanoramicCalendarResponse.self, from: unknown)
        XCTAssertEqual(live.sourceNote, "Google 日历暂未核实")
        XCTAssertEqual(live.selectedDetail?.markers.map(\.displayTitle), ["星舟 续费 · 代码", "星舟 续费 · 备份"])
        let stale = try LifeJSON.decode(PanoramicCalendarResponse.self, from:
            payload(today, selected: today, google: #"{"connected":true,"stale":true}"#))
        XCTAssertEqual(stale.sourceNote, "Google 日历暂用上次记录")
        let disconnected = try LifeJSON.decode(PanoramicCalendarResponse.self, from:
            payload(today, selected: today, google: #"{"connected":false,"last_sync":"2026-12-12T07:06:00+00:00"}"#))
        XCTAssertEqual(disconnected.sourceNote, live.sourceNote)
        for google in [#"{"connected":true,"stale":false}"#, #"{"connected":false,"accounts":[]}"#] {
            let current = try LifeJSON.decode(PanoramicCalendarResponse.self, from: payload(today, selected: today, google: google))
            XCTAssertNil(current.sourceNote)
            XCTAssertNotEqual(live.emptyDayText, current.emptyDayText)
            XCTAssertEqual(stale.emptyDayText, live.emptyDayText)
        }
        let pulse = try LifeJSON.decode(CompanionPulse.self, from:
            Data(#"{"calendar_source":"unknown","renewal_source":"current","due_soon":[]}"#.utf8))
        XCTAssertEqual(pulse.calendarNote, live.sourceNote)
        XCTAssertNil(pulse.renewalNote)
    }

    @MainActor
    func testCalendarRolloverKeepsExplicitSelection() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: dir) }
        let model = HakoniwaModel(snapshotCache: LocalSnapshotCache(directory: dir), appearanceMode: .light)
        for selected in ["2026-12-31", "2026-12-20"] {
            model.calendarSelectedDate = selected
            model.calendarMonth = "2026-12"
            model.calendarSnapshot = try LifeJSON.decode(PanoramicCalendarResponse.self, from:
                Data(#"{"today":"2026-12-31","month":"2026-12","selected_date":"\#(selected)"}"#.utf8))
            await model.refreshCalendarIfNeeded(today: "2027-01-01")
            XCTAssertNil(model.calendarSnapshot)
            let expected = selected == "2026-12-31" ? "2027-01-01" : selected
            XCTAssertEqual(model.calendarSelectedDate, expected)
            XCTAssertEqual(model.calendarMonth, String(expected.prefix(7)))
        }
    }

    @MainActor
    func testUnavailableActionsDoNotReportSuccess() async {
        let life = HakoniwaModel(appearanceMode: .light)
        life.owner = false
        let results = [
            await life.completePromise(-1),
            await life.markDeskCardDone("fixture"),
            await life.sendOutboxDraft(-1),
            await life.cancelOutboxDraft(-1)
        ]
        XCTAssertFalse(results.contains(true))
    }

    func testWorkshopPrioritizesPendingInputOverRunning() {
        XCTAssertEqual(T3ThreadSummary.Priority.allCases, [.attention, .live])
        var thread = T3ThreadSummary(threadId: "task", title: "测试", status: "running", hasPendingRequest: true)
        XCTAssertEqual(thread.priority, .attention)
        thread.hasPendingRequest = false
        XCTAssertEqual(thread.priority, .live)
        thread.status = "failed"
        XCTAssertEqual(thread.priority, .attention)
        thread.settled = true
        XCTAssertNil(thread.priority)
    }

    @MainActor
    func testDefaultTabIsChatAndSpaceRoutingUsesHakoniwaFourTabHierarchy() {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("hibi-cache-\(UUID().uuidString)")
        let cache = LocalSnapshotCache(directory: dir)
        defer { try? FileManager.default.removeItem(at: dir) }

        let model = HakoniwaModel(snapshotCache: cache, appearanceMode: .light)

        XCTAssertEqual(model.selectedTab, .chat, "打开 App 默认直接落进聊天 Tab")
        XCTAssertEqual(model.destination, .chat)
        XCTAssertEqual(model.palette.preferredColorScheme, .light)

        model.destination = .space(.today)
        XCTAssertEqual(model.selectedTab, .today)
        XCTAssertTrue(model.morePath.isEmpty)

        model.selectedTab = .workshop
        XCTAssertEqual(model.selectedTab, .workshop, "开发编程（工坊）直接作为一级底栏入口")

        model.destination = .space(.economy)
        XCTAssertEqual(model.morePath, [.economy], "重空间从抽屉直接推入栈")
        XCTAssertEqual(model.destination, .space(.economy))

        model.destination = .chat
        XCTAssertEqual(model.selectedTab, .chat)
    }

    @MainActor
    func testNijikaAvatarMoodFollowsStateAndNeverUsesDrumAssets() {
        let allMoods: [NijikaAvatarMood] = [.idle, .thinking, .working, .celebrating, .focusing, .sleepy]
        for mood in allMoods {
            XCTAssertFalse(mood.imageName.localizedCaseInsensitiveContains("drum"), "严格遵守用户约束：不得使用架子鼓素材")
            XCTAssertFalse(mood.pillLabel.isEmpty)
        }

        let model = HakoniwaModel(appearanceMode: .light)
        model.her = try? LifeJSON.decode(HerPresence.self, from: Data(#"{"online": true, "line": ""}"#.utf8))
        model.running = true
        XCTAssertEqual(model.currentAvatarMood(focusActive: false), .thinking)

        model.running = false
        model.celebratingAvatar = true
        XCTAssertEqual(model.currentAvatarMood(focusActive: false), .celebrating)

        model.celebratingAvatar = false
        XCTAssertEqual(model.currentAvatarMood(focusActive: true), .focusing)

        model.her = try? LifeJSON.decode(HerPresence.self, from: Data(#"{"online": false, "line": ""}"#.utf8))
        XCTAssertEqual(model.currentAvatarMood(focusActive: false), .sleepy)
    }

    @MainActor
    func testChatModelsResponseAndTitleBadge() throws {
        let raw = Data("""
        {
          "models": ["slot/chat", "claude-sonnet-4-6", "gemini-3.8-flash-high", "grok-4.7-xhigh"],
          "default": "slot/chat",
          "default_meta": {
            "managed": true,
            "resolved_model": "claude-opus-4-6",
            "display_name": "默认 · claude-opus-4-6",
            "fallbacks": ["gemini-4-argon", "grok-4.7-xhigh"]
          }
        }
        """.utf8)
        let resp = try LifeJSON.decode(ChatModelsResponse.self, from: raw)
        XCTAssertEqual(resp.models.count, 4)
        XCTAssertEqual(resp.defaultModel, "slot/chat")
        XCTAssertEqual(resp.defaultMeta?.displayName, "默认 · claude-opus-4-6")

        let model = HakoniwaModel(appearanceMode: .light)
        model.availableModels = resp.models
        model.defaultModel = resp.defaultModel
        model.defaultModelMeta = resp.defaultMeta
        model.chatEffort = .auto
        model.selectedModel = "slot/chat"
        XCTAssertEqual(model.displayName(forModel: "slot/chat"), "默认 · claude-opus-4-6")
        XCTAssertEqual(model.activeModelName, "默认 · claude-opus-4-6")
        XCTAssertNil(model.chatModelBadge, "默认状态顶栏名牌什么都不加")

        model.selectedModel = "claude-sonnet-4-6"
        XCTAssertEqual(model.chatModelBadge, "sonnet-4-6")

        model.chatEffort = .deep
        XCTAssertEqual(model.chatModelBadge, "sonnet-4-6 深想")
        XCTAssertEqual(HakoniwaModel(appearanceMode: .light).chatEffort, .deep, "思考挡位重开应用后还在")

        model.chatEffort = .auto
        model.selectedModel = ""
        model.defaultModel = "gpt-6.2-astra"
        XCTAssertNil(model.chatModelBadge)
        model.selectedModel = ""
    }

    @MainActor
    func testRenewalFactsRemainSeparateFromNextLookAndOfflineSnapshots() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let cache = LocalSnapshotCache(directory: dir)
        defer { try? FileManager.default.removeItem(at: dir) }
        let current = Data(#"{"due_soon":[{"key":"due:nenrin_account:2026-11-10:801","kind":"renew","title":"合成同名","label":"续费","date":"2026-11-10"},{"key":"due:manual_subscription:2026-11-10:2","kind":"renew","title":"合成同名","label":"扣费","date":"2026-11-10"}],"renewal_source":"current"}"#.utf8)
        cache.save(current, for: "pulse")
        cache.save(Data(#"{"remembers":[{"id":1,"title":"合成同名","next_look":"2026-11-15T10:00:00+09:00"}]}"#.utf8), for: "side")
        let model = HakoniwaModel(snapshotCache: cache, appearanceMode: .light)
        model.hydrateFromCache(hasSession: true)
        let pulse = try XCTUnwrap(model.companionPulse)
        XCTAssertEqual(Set(pulse.renewals.map(\.id)).count, 2)
        XCTAssertEqual(pulse.renewals.first?.date, "2026-11-10")
        XCTAssertEqual(model.herSide?.remembers.first?.nextLook, "2026-11-15T10:00:00+09:00")
        XCTAssertNotNil(pulse.renewalNote)
        XCTAssertTrue(pulse.cached(hasSession: false).renewals.isEmpty)
        XCTAssertNil(try LifeJSON.decode(CompanionPulse.self, from: current).renewalNote)
        let empty = Data(#"{"due_soon":[],"renewal_source":"current"}"#.utf8)
        let unknown = Data(#"{"due_soon":[],"renewal_source":"unknown"}"#.utf8)
        let noBills = try LifeJSON.decode(CompanionPulse.self, from: empty)
        let unverified = try LifeJSON.decode(CompanionPulse.self, from: unknown)
        XCTAssertNil(noBills.renewalNote)
        XCTAssertNotNil(unverified.renewalNote)
        XCTAssertNotEqual(noBills.cached(hasSession: true).renewalNote, unverified.cached(hasSession: true).renewalNote)
    }

    @MainActor
    func testLocalSnapshotCacheHydratesWarmStateAndClearsOnLogout() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("hibi-cache-\(UUID().uuidString)")
        let cache = LocalSnapshotCache(directory: dir)
        defer { try? FileManager.default.removeItem(at: dir) }

        cache.save(Data(#"{"ok":true,"version":9,"reason_note":"早安，今天把立牌寄掉就行。","curated_by":"nijika","reason_hidden":false,"manifest":{"curated_cards":[]}}"#.utf8), for: "desk")
        cache.save(Data(#"{"pending":[{"id":7,"key":"k","kind":"整理","title":"确认安排"}],"cards":[],"drafts":[],"mail_todo":[],"promises":[]}"#.utf8), for: "decide")
        cache.save(Data(#"{"thread":{"id":1,"title":"虹夏","pin":"main"},"has_more":false,"messages":[{"id":10,"role":"assistant","parts":[{"type":"text","text":"昨晚聊到这儿"}],"status":"done"}]}"#.utf8), for: "main_thread")

        let model = HakoniwaModel(snapshotCache: cache, appearanceMode: .light)
        model.hydrateFromCache(hasSession: true)

        XCTAssertTrue(model.owner)
        XCTAssertEqual(model.spaceDesk?.version, 9)
        XCTAssertEqual(model.decide?.pending.first?.id, 7)
        XCTAssertEqual(model.messages.first?.plainText, "昨晚聊到这儿")

        await model.logout()
        XCTAssertNil(cache.loadData(for: "desk"), "退出登录必须彻底清空本地快照缓存")
        XCTAssertNil(cache.loadData(for: "decide"))
        XCTAssertNil(cache.loadData(for: "main_thread"))
    }

    @MainActor
    func testMainThreadAndSideThreadsAreCleanlySeparatedAndDraftsIsolatedPerThread() {
        let model = HakoniwaModel(appearanceMode: .dark)
        let main = ChatThreadSummary(id: 1, title: "虹夏", preview: "晚上好", unread: false, pin: "main")
        let sideA = ChatThreadSummary(id: 2, title: "立牌运费", preview: "怎么算", unread: true, pin: nil)
        let sideB = ChatThreadSummary(id: 3, title: "周报草稿", preview: "", unread: false, pin: nil)

        model.pinnedThreads = [main]
        model.threads = [main, sideA, sideB]
        model.currentThread = main
        model.draft = "留在主会话的草稿"

        XCTAssertEqual(model.mainThread?.id, 1)
        XCTAssertTrue(model.isInMainThread)
        XCTAssertEqual(model.sideThreads.map(\.id), [2, 3])

        model.draftsByThread[1] = model.draft
        model.currentThread = sideA
        model.draft = "留在副话题的草稿"
        model.draftsByThread[2] = model.draft
        XCTAssertFalse(model.isInMainThread)
        XCTAssertEqual(model.draftsByThread[1], "留在主会话的草稿")
        XCTAssertEqual(model.draftsByThread[2], "留在副话题的草稿")
    }

    @MainActor
    func testLogoutClearsAllPrivateSpaceCachesAndDrafts() async throws {
        let model = HakoniwaModel(appearanceMode: .light)
        model.owner = true
        model.draft = "敏感草稿"
        model.draftsByThread = [1: "草稿 A", 2: "草稿 B"]
        model.observatory = try LifeJSON.decode(ObservatorySnapshot.self, from: Data(#"{"personal_finance":{"month_spent":48200,"currency":"JPY"}}"#.utf8))
        model.dayPage = try LifeJSON.decode(DayPageResponse.self, from: Data(#"{"frozen":true,"page":{"date":"2026-11-22","words":[{"at":"21:10","text":"私密内容"}]}}"#.utf8))
        model.mailbox = try LifeJSON.decode(MailboxListResponse.self, from: Data(#"{"filter":"useful","messages":[{"id":"m1","subject":"私密邮件"}]}"#.utf8))
        model.sanctuaryCreations = try LifeJSON.decode([SanctuaryCreation].self, from: Data(#"[{"id":1,"slug":"tool","title":"小工具"}]"#.utf8))
        model.calendarSnapshot = try LifeJSON.decode(PanoramicCalendarResponse.self, from: Data(#"{"today":"2026-11-23","month":"2026-11"}"#.utf8))
        model.t3Overview = T3OverviewResponse(reachable: true, threads: [T3ThreadSummary(threadId: "t-1", title: "测试会话", status: "running")])
        model.activeT3Target = T3ThreadJumpTarget(threadId: "t-1", environmentId: "env-1")

        let beforeEpoch = model.authEpoch
        await model.logout()

        XCTAssertEqual(model.authEpoch, beforeEpoch + 1, "退出必须立即推进鉴权代次以拦截在途旧回包")
        XCTAssertFalse(model.owner)
        XCTAssertTrue(model.draft.isEmpty)
        XCTAssertTrue(model.draftsByThread.isEmpty)
        XCTAssertNil(model.observatory)
        XCTAssertNil(model.t3Overview)
        XCTAssertNil(model.activeT3Target)
        XCTAssertNil(model.activeT3FullWorkbench)
        XCTAssertNil(model.dayPage)
        XCTAssertNil(model.dailyReview)
        XCTAssertNil(model.footprintsReview)
        XCTAssertNil(model.rhythmReview)
        XCTAssertNil(model.reviewSessions)
        XCTAssertNil(model.calendarSnapshot)
        XCTAssertNil(model.mailbox)
        XCTAssertTrue(model.sanctuaryCreations.isEmpty)
        XCTAssertNil(model.decide)
        XCTAssertNil(model.herSide)
        XCTAssertEqual(model.destination, .chat)
    }

    func testNewChatDetailPaginationWidgetsSecretAndGotoDecode() throws {
        let raw = Data("""
        {
          "thread": {"id": 1, "title": "虹夏", "pin": "main", "unread": false},
          "has_more": true,
          "earliest_id": 100,
          "messages": [
            {
              "id": 100,
              "role": "user",
              "created_at": "2026-11-22T22:15:00+09:00",
              "parts": [{"type": "text", "text": "帮我选一个方案"}],
              "status": "done"
            },
            {
              "id": 101,
              "parent_id": 100,
              "role": "assistant",
              "created_at": "2026-11-23T08:05:00+09:00",
              "mark": "good",
              "parts": [
                {"type": "thinking", "text": "先核对一下今天的日程"},
                {"type": "text", "text": "我准备了两个方案，你点一下就行。"},
                {"type": "items", "items": [{"id": 55, "title": "记下了今天午饭", "state": "done", "can_undo": true}]},
                {"type": "page", "slug": "split-calc", "name": "分账小工具"},
                {"type": "goto", "page": "economy", "label": "去经济看看"},
                {"type": "secret_request", "id": "sec-1", "label": "填入 OpenAI Key", "hint": "只发给本地保险箱", "state": "open"},
                {
                  "type": "widget",
                  "id": "w-1",
                  "prompt": "要现在发出邮件吗？",
                  "options": [
                    {"label": "现在发", "value": "send", "style": "primary"},
                    {"label": "稍后再说", "value": "later"}
                  ],
                  "allow_custom": true,
                  "state": "open"
                }
              ],
              "status": "done"
            }
          ]
        }
        """.utf8)

        let detail = try LifeJSON.decode(ChatThreadDetailResponse.self, from: raw)
        XCTAssertTrue(detail.hasMore)
        XCTAssertEqual(detail.earliestId, 100)
        XCTAssertEqual(detail.messages.count, 2)
        XCTAssertEqual(detail.messages[0].dayKey, "2026-11-22")
        XCTAssertEqual(detail.messages[0].timeLabel, "22:15")

        let reply = detail.messages[1]
        XCTAssertEqual(reply.dayKey, "2026-11-23")
        XCTAssertEqual(reply.mark, "good")
        XCTAssertEqual(reply.thinkingText, "先核对一下今天的日程")
        XCTAssertEqual(reply.opItems.first?.canUndo, true)
        XCTAssertEqual(reply.pageSlugs.first?.slug, "split-calc")
        XCTAssertEqual(reply.gotoTargets.first?.target, "economy")
        XCTAssertEqual(reply.secretRequests.first?.id, "sec-1")
        XCTAssertEqual(reply.widgets.first?.id, "w-1")
        XCTAssertEqual(reply.widgets.first?.options?.count, 2)
    }

    func testRealObservatoryDayPageCalendarMailboxAndSanctuaryPayloadsDecode() throws {
        // 真实后端 observatory.py 合同（received_30d / purchases_30d / in_transit_total / books / daily_series）
        let obs = try LifeJSON.decode(ObservatorySnapshot.self, from: Data("""
        {
          "generated_at": "2026-11-23T12:00:00+09:00",
          "personal_finance": {
            "month_spent": 48200,
            "budget_total": 120000,
            "budget_remaining": 71800,
            "currency": "JPY",
            "daily_series": [{"date": "2026-11-21", "amount": 5890}, {"date": "2026-11-22", "amount": 3200}],
            "categories": [{"name": "餐饮", "amount": 22000, "currency": "JPY", "ratio": 0.46}],
            "recent_items": [{"id": 1, "date": "2026-11-22", "merchant": "松屋", "category": "餐饮", "amount": 890, "currency": "JPY"}]
          },
          "books": {
            "daigou": {"count": 6, "paid_by_currency": {"JPY": 34000}, "back_by_currency": {"JPY": 28000}, "outstanding_by_currency": {"JPY": 6000}},
            "partner": {"book": "合伙卡牌", "currency": "JPY", "profit_jpy": 19500, "received_30d": 68000, "orders_30d": 4, "spent_30d": 48500},
            "own": {"book": "自营", "currency": "JPY", "received_30d": 186000, "orders_30d": 19, "spent_30d": 121800}
          },
          "mercari_studio": {
            "received_30d": 186000,
            "purchases_30d": 121800,
            "in_transit_total": 38500,
            "settled_count": 19,
            "funnel": [{"stage": "awaiting_shipment", "label": "待发货", "count": 2, "amount": 12400}],
            "shop": {"mine": {"profit_jpy": 64200, "cost_missing": 0}, "net_missing": 0}
          },
          "projects_momentum": [
            {
              "id": "hakoniwa", "slug": "hakoniwa", "name": "箱庭",
              "status": "active", "milestone": "手机端旗舰改版",
              "active_days_7d": 7, "awaiting_count": 1,
              "failures_preview": ["watch 同步超时"],
              "daily_activity": [{"date": "2026-11-22", "count": 4}]
            }
          ]
        }
        """.utf8))
        XCTAssertEqual(obs.personalFinance?.monthSpent, 48200)
        XCTAssertEqual(obs.personalFinance?.dailySeries.count, 2)
        XCTAssertEqual(obs.books?.daigou?.count, 6)
        XCTAssertEqual(obs.books?.daigou?.outstandingByCurrency["JPY"], 6000)
        XCTAssertEqual(obs.books?.partner?.orders30d, 4)
        XCTAssertEqual(obs.mercariStudio?.received30d, 186000)
        XCTAssertEqual(obs.mercariStudio?.purchases30d, 121800)
        XCTAssertEqual(obs.mercariStudio?.inTransitTotal, 38500)
        XCTAssertEqual(obs.mercariStudio?.settledCount, 19)
        XCTAssertEqual(obs.mercariStudio?.awaitingShipmentCount, 2)
        XCTAssertEqual(obs.projects.first?.activeDays, 7)
        XCTAssertEqual(obs.projects.first?.failuresPreview.first, "watch 同步超时")

        // 真实 day_page.py 16 板块
        let day = try LifeJSON.decode(DayPageResponse.self, from: Data("""
        {
          "frozen": true,
          "version": 2,
          "page": {
            "date": "2026-11-22",
            "weekday": "周日",
            "words": [{"at": "21:10", "text": "今天终于把台面整理顺了", "where": "家"}],
            "journal": [{"body": "安静高效地写完了一版设计。", "mood": "踏实"}],
            "places": [{"name": "早稻田 63 号馆", "arrived": "14:00", "departed": "17:30"}],
            "music": {"plays": 18, "top": [{"title": "Nevermore", "artist": "结束乐队", "times": 4}]},
            "money": {"totals": {"支出": {"JPY": 2480}}, "items": [{"id": 1, "merchant": "松屋", "amount": 890, "currency": "JPY"}]},
            "events": [{"title": "组会", "time": "15:00", "location": "63号馆"}],
            "made": [{"project": "箱庭", "title": "重构经济 4 本账"}],
            "unavailable": {"sleep": "未佩戴手表"}
          }
        }
        """.utf8))
        XCTAssertTrue(day.frozen)
        XCTAssertEqual(day.page?.places.first?.name, "早稻田 63 号馆")
        XCTAssertEqual(day.page?.music?.plays, 18)
        XCTAssertEqual(day.page?.money?.totals["支出"]?["JPY"], 2480)
        XCTAssertEqual(day.page?.made.first?.title, "重构经济 4 本账")
        XCTAssertEqual(day.page?.unavailable["sleep"], "未佩戴手表")

        // 真实全景日历合同
        let cal = try LifeJSON.decode(PanoramicCalendarResponse.self, from: Data("""
        {
          "today": "2026-11-23",
          "month": "2026-11",
          "selected_date": "2026-11-23",
          "selected_detail": {
            "date": "2026-11-23",
            "events": [{"id": "e1", "title": "及川研组会", "start_at": "2026-11-23T15:00:00+09:00", "location": "63号馆"}],
            "markers": [{"kind": "deadline", "title": "立牌包裹截单", "badge": "21:00"}]
          },
          "agenda_7d": [{"date": "2026-11-23", "rel_label": "今天", "events": [], "markers": []}]
        }
        """.utf8))
        XCTAssertEqual(cal.selectedDetail?.events.first?.title, "及川研组会")
        XCTAssertEqual(cal.selectedDetail?.markers.first?.badge, "21:00")
        XCTAssertEqual(cal.agenda7d.first?.relLabel, "今天")

        // 真实邮箱多账号 + 翻页
        let mail = try LifeJSON.decode(MailboxListResponse.self, from: Data("""
        {
          "filter": "useful",
          "next_page": "tok_next_2",
          "accounts": [{"email": "me@example.com", "kind": "gmail", "needs_reauth": false}],
          "messages": [
            {"id": "m1", "subject": "周四组会资料", "from": "及川先生 <sensei@example.com>", "date": "2026-11-23T09:00:00+09:00", "snippet": "请提前发一版", "unread": true}
          ]
        }
        """.utf8))
        XCTAssertEqual(mail.messages.first?.senderName, "及川先生")
        XCTAssertEqual(mail.nextPage, "tok_next_2")
        XCTAssertEqual(mail.accounts.first?.email, "me@example.com")

        // 真实自留地版本与放置位
        let creations = try LifeJSON.decode([SanctuaryCreation].self, from: Data("""
        [{"id": 9, "slug": "split-calc", "kind": "mini_tool", "title": "汇率分账器", "nijika_words": "算代购方便点", "version": 3, "pinned": true, "heart": true, "seen": false}]
        """.utf8))
        XCTAssertEqual(creations.first?.title, "汇率分账器")
        XCTAssertEqual(creations.first?.version, 3)
        XCTAssertEqual(creations.first?.seen, false)
    }

    func testChatMarkdownParsesBlocksTablesCodeAndQuotes() {
        let blocks = ChatMarkdown.parseBlocks("""
        ## 今日重点
        > 先寄包裹，再开组会

        | 项目 | 金额 |
        | --- | --- |
        | 餐饮 | ¥22,000 |
        | 交通 | ¥11,800 |

        ```swift
        let total = 22000 + 11800
        ```
        """)
        XCTAssertEqual(blocks.count, 4)
        guard case .heading(_, 2, "今日重点") = blocks[0] else { return XCTFail("应识别二级标题") }
        guard case .quote(_, "先寄包裹，再开组会") = blocks[1] else { return XCTFail("应识别引用块") }
        guard case let .table(_, headers, rows) = blocks[2] else { return XCTFail("应识别表格") }
        XCTAssertEqual(headers, ["项目", "金额"])
        XCTAssertEqual(rows.count, 2)
        guard case let .code(_, lang, code) = blocks[3] else { return XCTFail("应识别代码块") }
        XCTAssertEqual(lang, "swift")
        XCTAssertEqual(code, "let total = 22000 + 11800")
    }

    @MainActor
    func testAppearanceModeDefaultsToSystemAndResolvesLightAndDarkPalettes() {
        let suiteKey = HakoniwaModel.appearanceKey
        let prev = UserDefaults.standard.string(forKey: suiteKey)
        UserDefaults.standard.removeObject(forKey: suiteKey)
        defer {
            if let prev { UserDefaults.standard.set(prev, forKey: suiteKey) }
            else { UserDefaults.standard.removeObject(forKey: suiteKey) }
        }

        let model = HakoniwaModel()
        XCTAssertEqual(model.appearanceMode, .system, "未手动指定外观时应默认跟随系统深浅色")
        XCTAssertNil(model.palette(for: .light).preferredColorScheme)
        XCTAssertTrue(model.palette(for: .light).isLight)
        XCTAssertFalse(model.palette(for: .dark).isLight)

        model.appearanceMode = .light
        XCTAssertEqual(model.palette(for: .dark).preferredColorScheme, .light)
        XCTAssertTrue(model.palette(for: .dark).isLight)

        model.appearanceMode = .wallpaper
        XCTAssertEqual(model.palette(for: .light).preferredColorScheme, .dark)
        XCTAssertTrue(model.palette(for: .light).isWallpaper)
    }

    func testAppTabActiveSymbolsUseFilledVariants() {
        for tab in AppTab.allCases {
            XCTAssertTrue(tab.activeSymbol.hasSuffix(".fill"), "选中态图标 \(tab.activeSymbol) 应使用实心变体")
            XCTAssertNotEqual(tab.activeSymbol, tab.symbol)
        }
    }

    @MainActor
    func testAskAboutSpacePreservesSideThreadDraftAndAppliesPrefillToMainThread() async {
        let model = HakoniwaModel(appearanceMode: .light)
        let main = ChatThreadSummary(id: 1, title: "虹夏", preview: "", unread: false, pin: "main")
        let side = ChatThreadSummary(id: 2, title: "立牌核算", preview: "", unread: false, pin: nil)
        model.pinnedThreads = [main]
        model.threads = [main, side]
        model.currentThread = side
        model.draft = "旁聊里写到一半的话"
        model.messages = [ChatMessage(id: 1, role: "assistant", parts: [ChatPart(type: "text", text: "你好")], status: "done")]

        // 模拟无后端 client 时 openMainThread 切换本地目标会话：先预置主会话已有消息或直接走切换逻辑
        model.draftsByThread[1] = ""
        model.currentThread = side
        model.draft = "旁聊里写到一半的话"

        await model.askAboutSpace(.mail, object: "msg-42", label: "邮件 · 组会确认", prefill: "帮我拟一封回信草稿")

        XCTAssertEqual(model.draftsByThread[2], "旁聊里写到一半的话", "不得把拟稿提示词覆写进旁聊草稿")
        XCTAssertEqual(model.pendingScope?.area, "mail")
        XCTAssertEqual(model.pendingScope?.object, "msg-42")
        XCTAssertEqual(model.draft, "帮我拟一封回信草稿")
    }

    func testMuseChromeMetricsSitsSnuglyAboveHomeIndicator() {
        // 有 Home Indicator 机型（底部安全区 34pt）：高 52pt 紧凑无字胶囊下沿沉入安全区至 20pt，上沿 72pt，额外滚动让位 46pt
        XCTAssertEqual(MuseChromeMetrics.tabBarHeight, 52)
        XCTAssertEqual(MuseChromeMetrics.tabBarHorizontalInset, 28)
        XCTAssertEqual(MuseChromeMetrics.tabBarBottomOffset(hardwareBottom: 34), 20)
        XCTAssertEqual(MuseChromeMetrics.tabBarTopFromScreenBottom(hardwareBottom: 34), 72)
        XCTAssertEqual(MuseChromeMetrics.tabClearance(hardwareBottom: 34), 46)
        // 无 Home Indicator 窗口回退到 10pt
        XCTAssertEqual(MuseChromeMetrics.tabBarBottomOffset(hardwareBottom: 0), 10)
    }

    @MainActor
    func testChatGotoOpensDismissiblePeekSheetAndLightboxStaysInPlace() async {
        let model = HakoniwaModel(appearanceMode: .light)
        model.owner = true
        model.selectedTab = .chat

        // 对话里点「去画桌看看」应在当前对话上方拉起可下拉收起的空间面板，绝不切走底栏或跳出聊天上下文
        model.openSpacePeekFromChat("atelier")
        XCTAssertEqual(model.activeChatSpacePeek, .atelier)
        XCTAssertEqual(model.selectedTab, .chat, "对话内查看空间胶囊不得强行切走聊天底栏")
        XCTAssertTrue(model.morePath.isEmpty)

        // 对话里点图片应进入原位全屏看图层，不走外部新页面
        let sample = UIGraphicsImageRenderer(size: CGSize(width: 64, height: 96)).image { ctx in
            UIColor.orange.setFill()
            ctx.fill(CGRect(x: 0, y: 0, width: 64, height: 96))
        }
        model.presentLightbox(image: sample, title: "锁屏壁纸", sourcePath: "/api/atelier/images/1803/image")
        XCTAssertEqual(model.activeLightbox?.title, "锁屏壁纸")
        XCTAssertEqual(model.activeLightbox?.sourcePath, "/api/atelier/images/1803/image")
        XCTAssertEqual(model.selectedTab, .chat)

        // 退出登录必须一并清空看图层、半屏空间与画桌列表缓存
        model.atelierImages = [AtelierResultItem(id: 1803, title: "下北泽清晨")]
        await model.logout()
        XCTAssertNil(model.activeLightbox)
        XCTAssertNil(model.activeChatSpacePeek)
        XCTAssertTrue(model.atelierImages.isEmpty)
    }

    func testSpaceWallpaperMetaDecodesAbsentPayloadWithoutThrowing() throws {
        let absent = try LifeJSON.decode(SpaceWallpaperMeta.self, from: Data(#"{"ok":true,"present":false}"#.utf8))
        XCTAssertFalse(absent.present)
        XCTAssertNil(absent.url)

        let present = try LifeJSON.decode(
            SpaceWallpaperMeta.self,
            from: Data(#"{"ok":true,"present":true,"url":"/api/space/wallpaper/image?v=1","content_type":"image/webp"}"#.utf8)
        )
        XCTAssertTrue(present.present)
        XCTAssertEqual(present.url, "/api/space/wallpaper/image?v=1")
    }

    @MainActor
    func testRootViewEliminatesGhostUITabBarAndSafeAreaClipping() throws {
        guard let scene = UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene }).first else {
            throw XCTSkip("无可用 UIWindowScene")
        }
        let appModel = AppModel()
        let life = HakoniwaModel(appearanceMode: .light)
        life.owner = true

        let window = UIWindow(windowScene: scene)
        let rootView = RootView()
            .environmentObject(appModel)
            .environment(life)
            .environmentObject(appModel.store)
            .environmentObject(appModel.recorder)
            .environmentObject(appModel.watch)
        window.rootViewController = UIHostingController(rootView: rootView)
        window.makeKeyAndVisible()
        defer {
            window.isHidden = true
            window.rootViewController = nil
        }

        RunLoop.main.run(until: Date().addingTimeInterval(0.4))

        func findTabBars(in view: UIView) -> [UITabBar] {
            var res: [UITabBar] = []
            if let tb = view as? UITabBar { res.append(tb) }
            for sub in view.subviews { res.append(contentsOf: findTabBars(in: sub)) }
            return res
        }
        XCTAssertTrue(
            findTabBars(in: window).isEmpty,
            "RootView 主舞台不得残留原生 UITabBar（防止 iOS 27 悬浮液态玻璃底托透出造成双层胶囊边框）"
        )

        func collectClippedFrames(in view: UIView, root: UIView) -> [CGRect] {
            var res: [CGRect] = []
            if view.clipsToBounds || view.layer.masksToBounds {
                res.append(view.convert(view.bounds, to: root))
            }
            for sub in view.subviews {
                res.append(contentsOf: collectClippedFrames(in: sub, root: root))
            }
            return res
        }

        let screenH = window.bounds.height
        let hwBottom = window.safeAreaInsets.bottom
        if hwBottom > 0 {
            let fullWidthClips = collectClippedFrames(in: window, root: window).filter {
                abs($0.width - window.bounds.width) < 1 && $0.height > screenH * 0.7
            }
            // 严禁任何主舞台容器在静止态按 safeArea（screenH - hwBottom）一刀切掉顶栏状态栏或底栏圆弧
            for rect in fullWidthClips {
                XCTAssertGreaterThan(rect.maxY, screenH - hwBottom + 10, "主舞台静止态不得在底部安全区边界 \(screenH - hwBottom) 处硬裁切: \(rect)")
                XCTAssertLessThan(rect.minY, 10, "主舞台静止态不得在顶部状态栏边界硬裁切: \(rect)")
            }
        }
    }

    @MainActor
    private func collectAccessibilityLabels(in view: UIView) -> [String] {
        var labels = [view.accessibilityLabel].compactMap { $0 }
        if let elements = view.accessibilityElements as? [NSObject] {
            labels += elements.compactMap(\.accessibilityLabel)
        }
        return labels + view.subviews.flatMap { collectAccessibilityLabels(in: $0) }
    }

    @MainActor
    func testDraftStartsWithPreviewInsteadOfDirectSend() throws {
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let life = HakoniwaModel(appearanceMode: .light)
        life.owner = true
        let draft = try LifeJSON.decode(OutboxDraft.self, from: Data(#"{"id":77,"to":["test@example.com"],"body":"明天三点见"}"#.utf8))
        let window = UIWindow(windowScene: scene)
        window.rootViewController = UIHostingController(rootView:
            OutboxDraftRow(draft: draft, highlightPrimary: true).environment(life))
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        RunLoop.main.run(until: Date().addingTimeInterval(0.4))
        let labels = collectAccessibilityLabels(in: window)
        XCTAssertTrue(labels.contains("明天三点见"))
        XCTAssertTrue(labels.contains("查看并发送"))
        XCTAssertFalse(labels.contains("发送"))
    }

    @MainActor
    func testLockedTabsExposeOnlyCurrentUnlockPrompt() throws {
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let model = AppModel()
        let life = HakoniwaModel(appearanceMode: .light)
        life.owner = false
        let window = UIWindow(windowScene: scene)
        window.rootViewController = UIHostingController(rootView: RootView()
            .environmentObject(model).environment(life).environmentObject(model.store)
            .environmentObject(model.recorder).environmentObject(model.watch))
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        for tab in [AppTab.chat, .workshop, .today] {
            life.selectedTab = tab
            RunLoop.main.run(until: Date().addingTimeInterval(0.4))
        }
        let labels = collectAccessibilityLabels(in: window)
        XCTAssertTrue(labels.contains("解锁箱庭"))
        XCTAssertFalse(labels.contains("解锁进入"))
        XCTAssertFalse(labels.contains { $0.contains("解锁后管理") || $0.contains("解锁后查看收件箱") })
    }

    @MainActor
    func testKeyboardHidesFloatingTabBarAndMailTabDoesNotLeakDismissToolbar() throws {
        guard let scene = UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene }).first else {
            throw XCTSkip("无可用 UIWindowScene")
        }
        let appModel = AppModel()
        let life = HakoniwaModel(appearanceMode: .light)
        life.owner = true
        life.currentThread = ChatThreadSummary(id: 1, title: "虹夏", preview: "", unread: false, pin: "main")
        life.messages = try LifeJSON.decode([ChatMessage].self, from: Data("""
        [
          {"id": 1, "role": "user", "created_at": "2026-11-29T07:00:00+09:00", "parts": [{"type": "text", "text": "帮我看看今天日程"}], "status": "done"},
          {"id": 2, "parent_id": 1, "role": "assistant", "speaker": "nijika", "created_at": "2026-11-29T07:00:05+09:00", "parts": [{"type": "text", "text": "下午三点有组会，邮件我也收好了。"}], "status": "done"}
        ]
        """.utf8))
        life.mailbox = try LifeJSON.decode(MailboxListResponse.self, from: Data("""
        {
          "filter": "useful",
          "accounts": [{"email": "me@example.com", "kind": "gmail", "needs_reauth": false}],
          "messages": [
            {"id": "m1", "subject": "早稻田组会资料确认", "from": "及川先生 <s@example.com>", "date": "2026-11-29T06:00:00+09:00", "snippet": "请提前把终版贴到共享文件夹里。", "unread": true},
            {"id": "m2", "subject": "立牌包裹已揽收", "from": "雅玛多物流 <y@example.com>", "date": "2026-11-29T05:30:00+09:00", "snippet": "预计今晚 20:00 前送达指定地址。", "unread": false},
            {"id": "m3", "subject": "信用卡月度账单", "from": "SMBC <card@example.com>", "date": "2026-11-29T04:00:00+09:00", "snippet": "本月消费明细已生成。", "unread": false},
            {"id": "m4", "subject": "GitHub 安全提醒", "from": "GitHub <noreply@example.com>", "date": "2026-11-28T23:10:00+09:00", "snippet": "检测到新的部署密钥登录。", "unread": false},
            {"id": "m5", "subject": "下周研究讨论议程", "from": "及川研 <lab@example.com>", "date": "2026-11-28T19:00:00+09:00", "snippet": "请每位同学准备三分钟进展汇报。", "unread": false},
            {"id": "m6", "subject": "煤炉买家留言提醒", "from": "Mercari <m@example.com>", "date": "2026-11-28T16:40:00+09:00", "snippet": "商品已收到，感谢迅速发货。", "unread": false},
            {"id": "m7", "subject": "云主机月度账单回执", "from": "Oracle Cloud <oci@example.com>", "date": "2026-11-28T12:00:00+09:00", "snippet": "Always Free 实例本月无扣费。", "unread": false},
            {"id": "m8", "subject": "图书馆预约到期提醒", "from": "Waseda Library <lib@example.com>", "date": "2026-11-27T18:00:00+09:00", "snippet": "您预约的书籍已到馆保留三天。", "unread": false}
          ]
        }
        """.utf8))

        let window = UIWindow(windowScene: scene)
        let rootView = RootView()
            .environmentObject(appModel)
            .environment(life)
            .environmentObject(appModel.store)
            .environmentObject(appModel.recorder)
            .environmentObject(appModel.watch)
        window.rootViewController = UIHostingController(rootView: rootView)
        window.makeKeyAndVisible()
        defer {
            NotificationCenter.default.post(name: UIResponder.keyboardWillHideNotification, object: nil)
            window.isHidden = true
            window.rootViewController = nil
        }

        let shotDir = ProcessInfo.processInfo.environment["HK_VERIFY_SHOT_DIR"] ?? ""
        func snap(_ name: String) {
            guard !shotDir.isEmpty else { return }
            let image = UIGraphicsImageRenderer(bounds: window.bounds).image { _ in
                window.drawHierarchy(in: window.bounds, afterScreenUpdates: true)
            }
            try? image.pngData()?.write(to: URL(fileURLWithPath: "\(shotDir)/\(name).png"))
        }

        func hasFloatingTabButtons() -> Bool {
            let tabY = window.bounds.height - MuseChromeMetrics.tabBarBottomOffset(hardwareBottom: window.safeAreaInsets.bottom) - MuseChromeMetrics.tabBarHeight / 2
            let labels = Set(collectAccessibilityLabels(in: window))
            let hit = window.hitTest(CGPoint(x: window.bounds.midX, y: tabY), with: nil)
            return labels.contains("工坊") && hit != nil && hit !== window
        }

        // 1. 先进入今天页，再切回聊天页，验证底栏显隐与键盘工具栏洁净
        life.selectedTab = .today
        RunLoop.main.run(until: Date().addingTimeInterval(0.45))
        snap("01-today-tab")
        XCTAssertTrue(hasFloatingTabButtons(), "静止态底栏 3 格胶囊应可见")

        // 2. 切回聊天页，并触发键盘弹出通知
        life.selectedTab = .chat
        RunLoop.main.run(until: Date().addingTimeInterval(0.35))
        snap("02-chat-resting")

        NotificationCenter.default.post(name: UIResponder.keyboardWillShowNotification, object: nil)
        RunLoop.main.run(until: Date().addingTimeInterval(0.35))
        snap("03-chat-keyboard-shown")

        let labelsWhileKeyboard = collectAccessibilityLabels(in: window)
        XCTAssertFalse(
            labelsWhileKeyboard.contains("收起键盘"),
            "从邮箱切回聊天后，键盘工具栏不得残留 MailSpaceView 泄漏的「收起键盘」按钮压住发送钮"
        )
        XCTAssertFalse(
            labelsWhileKeyboard.contains("空间"),
            "键盘弹起期间，悬浮 4 格底栏应卸载退场，不得穿透半透明键盘底缘"
        )

        // 3. 键盘收起后底栏恢复
        NotificationCenter.default.post(name: UIResponder.keyboardWillHideNotification, object: nil)
        RunLoop.main.run(until: Date().addingTimeInterval(0.35))
        XCTAssertTrue(hasFloatingTabButtons(), "键盘收起后底栏 3 格胶囊应恢复")
    }

    @MainActor
    func testSanctuarySandboxedWebViewAllowsInlineHTMLAndBlocksExternalNavigation() async throws {
        guard let scene = UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene }).first else {
            throw XCTSkip("无可用 UIWindowScene")
        }
        let sandbox = SanctuarySandboxedWebView(
            slug: "test-calc",
            html: "<!DOCTYPE html><!-- <head> --><script>document.body.setAttribute('data-body-ready','1')</script><header><h1 id='title'>代购汇率速算器</h1></header>",
            isDark: false,
            onKvGet: { _ in nil },
            onKvSet: { _, _ in true },
            onTellNijika: { _ in }
        )
        let window = UIWindow(windowScene: scene)
        window.rootViewController = UIHostingController(rootView: sandbox.frame(width: 320, height: 240))
        window.makeKeyAndVisible()
        defer {
            window.isHidden = true
            window.rootViewController = nil
        }

        RunLoop.main.run(until: Date().addingTimeInterval(0.25))
        func findWebView(_ v: UIView) -> WKWebView? {
            if let wk = v as? WKWebView { return wk }
            for sub in v.subviews {
                if let found = findWebView(sub) { return found }
            }
            return nil
        }
        let wk = try XCTUnwrap(findWebView(window))
        var titleText: String?
        for _ in 0..<25 {
            RunLoop.main.run(until: Date().addingTimeInterval(0.12))
            titleText = (try? await wk.evaluateJavaScript("document.getElementById('title')?.textContent")) as? String
            if titleText == "代购汇率速算器" { break }
        }
        let inHeadCSP = (try? await wk.evaluateJavaScript("Boolean(document.head.querySelector('meta[http-equiv=\"Content-Security-Policy\"]'))")) as? Bool
        let bodyReady = (try? await wk.evaluateJavaScript("document.body.getAttribute('data-body-ready')")) as? String
        XCTAssertEqual(titleText, "代购汇率速算器")
        XCTAssertEqual(inHeadCSP, true, "带 <header> 的片段也必须把 CSP 注入真正的 <head> 中，严禁误插入正文")
        XCTAssertEqual(bodyReady, "1", "无 <head> 的裸 <script> 执行时 document.body 必须已就绪")
    }

    @MainActor
    func testT3WorkbenchModelsCookieAndCodexGuardrails() throws {
        let raw = Data("""
        {
          "ok": true,
          "configured": true,
          "reachable": true,
          "sampled_at": "2026-11-27T11:30:00Z",
          "environment": {"id": "env-wsl", "label": "WSL T3", "version": "0.1.11"},
          "peers": [
            {"environment_id": "env-mac", "label": "🐝", "connected": true, "mode": "paired"},
            {"environment_id": "env-oci", "label": "oci-macmini-services", "connected": true, "mode": "local-auto"}
          ],
          "pool": {
            "providers": [
              {"provider": "antigravity_hifumi", "label": "AGY·hifumi", "state": "ready", "today_ok": 12},
              {"provider": "codex", "label": "Codex", "state": "ready", "today_ok": 0},
              {"provider": "grok", "label": "Grok", "state": "cooling", "cooldown_remaining": "3m"}
            ]
          },
          "projects": [
            {"project_id": "p1", "environment_id": "env-wsl", "title": "hakoniwa", "project": "箱庭", "workspace": "/repo"}
          ],
          "threads": [
            {
              "thread_id": "mcp:launch:abc-1",
              "environment_id": "env-mac",
              "environment_label": "🐝",
              "project": "箱庭",
              "title": "把 T3 工坊集成进手机 App",
              "status": "waiting",
              "settled": false,
              "branch": "feat/ios-t3",
              "provider_label": "AGY·hifumi",
              "pending_request": {
                "request_id": "req-9",
                "prompt": "空间入口集合放进去还是拆开？",
                "options": ["集合放进项目与工坊", "单独拆一行"]
              },
              "updated_at": "2026-11-27T11:29:40Z"
            },
            {
              "thread_id": "t-done",
              "environment_id": "env-wsl",
              "environment_label": "WSL T3",
              "project": "年轮",
              "title": "已完成并收尾的旧会话",
              "status": "completed",
              "settled": true,
              "updated_at": "2026-11-27T08:00:00Z"
            }
          ]
        }
        """.utf8)

        let ov = try LifeJSON.decode(T3OverviewResponse.self, from: raw)
        XCTAssertEqual(ov.deviceChips.map(\.label), ["WSL", "MacBook 🐝", "OCI"])
        XCTAssertFalse(
            ov.providerChoices.contains(where: { $0.id.lowercased().contains("codex") }),
            "严守年轮 ref：手机端新开会话候选不得暴露低额度 Codex"
        )

        let model = HakoniwaModel(appearanceMode: .light)
        model.owner = true
        model.t3Overview = ov
        XCTAssertEqual(model.t3ActiveThreads.count, 1)
        XCTAssertEqual(model.t3ActiveThreads.first?.statusLabel, "等答复")

        let embedURL = T3WorkbenchURLBuilder.makeURL(
            origin: "https://hakoniwa.example.com",
            environmentId: "env-mac",
            threadId: "mcp:launch:abc-1",
            isLight: true
        )
        XCTAssertEqual(
            embedURL?.absoluteString,
            "https://hakoniwa.example.com/t3-app/?surface=ios&appearance=light#/env-mac/mcp%3Alaunch%3Aabc-1"
        )

        let cookie = T3AuthenticatedWebView.makeSessionCookie(
            serverURL: URL(string: "https://hakoniwa.example.com")!,
            token: "sess_token_123"
        )
        XCTAssertEqual(cookie?.name, "hk_session")
        XCTAssertEqual(cookie?.domain, "hakoniwa.example.com")
        XCTAssertEqual(cookie?.isSecure, true)

        let butlerCard = try LifeJSON.decode(DecideButlerItem.self, from: Data("""
        {
          "id": 99,
          "kind": "待办",
          "title": "工坊会话等你确认入口位置",
          "action": {"type": "t3_respond", "environment_id": "env-mac", "thread_id": "mcp:launch:abc-1", "request_id": "req-9"}
        }
        """.utf8))
        XCTAssertEqual(butlerCard.t3JumpTarget?.environmentId, "env-mac")
        XCTAssertEqual(butlerCard.t3JumpTarget?.threadId, "mcp:launch:abc-1")
        XCTAssertEqual(model.t3AttentionCount, 1)

        let richDetail = try LifeJSON.decode(T3ThreadDetailResponse.self, from: Data("""
        {
          "ok": true,
          "meta": {
            "thread_id": "t-1",
            "title": "原生 T3 升级",
            "status": "running",
            "model": "gemini-4-neon",
            "model_options": {"thought_level": "high"},
            "runtime_mode": "auto-accept-edits",
            "interaction_mode": "plan"
          },
          "git": {
            "total_additions": 42,
            "total_deletions": 7,
            "diff_files": [{"path": "hakoniwa/t3_rpc.py", "status": "modified", "additions": 42, "deletions": 7, "patch": "+ok"}]
          },
          "activities": [{"id": "a1", "type": "command_execution", "status": "running", "title": "pytest"}],
          "queued_messages": [{"run_id": "rq1", "text": "跑完帮我装真机"}],
          "messages": [{"id": "m1", "role": "user", "text": "开始", "attachments": [{"id": "att1", "type": "image", "name": "shot.png", "mime_type": "image/png", "size_bytes": 1024}]}]
        }
        """.utf8))
        XCTAssertTrue(richDetail.meta.isPlanMode)
        XCTAssertEqual(richDetail.meta.effortValue, "high")
        XCTAssertEqual(richDetail.git?.diffFiles.first?.fileName, "t3_rpc.py")
        XCTAssertEqual(richDetail.activities.first?.isRunning, true)
        XCTAssertEqual(richDetail.queuedMessages.first?.text, "跑完帮我装真机")
        XCTAssertEqual(richDetail.messages.first?.attachments.first?.name, "shot.png")
    }

    @MainActor
    func testT3Phase2TimelinePlansSubagentsAndDeepLink() throws {
        // 1. 按真实 ordinal 穿插时间线：已完成工具收为 1 条摘要，尾部仅保留最新 1 条思考 + 真正仍在跑的步骤（杜绝满屏转圈）
        let msgs = [
            T3ThreadMessage(id: "m1", role: "user", text: "第一步", runId: "r1", ordinal: 0),
            T3ThreadMessage(id: "m2", role: "assistant", text: "代码已全部写完，开始跑测试", runId: "r1", ordinal: 3),
        ]
        let acts = [
            T3ThreadActivity(id: "a1", runId: "r1", ordinal: 1, type: "command_execution", status: "completed", title: "执行 rg"),
            T3ThreadActivity(id: "a2", runId: "r1", ordinal: 2, type: "file_change", status: "completed", title: "hakoniwa/mail.py"),
            T3ThreadActivity(id: "a3", runId: "r1", ordinal: 4, type: "command_execution", status: "completed", title: "执行 pytest"),
            T3ThreadActivity(id: "a4", runId: "r1", ordinal: 5, type: "reasoning", status: "completed", title: "思考过程", summary: "主工程已编译通过，准备跑单测"),
            T3ThreadActivity(id: "a5", runId: "r1", ordinal: 6, type: "command_execution", status: "running", title: "执行 xcodebuild"),
        ]
        let timeline = T3TimelineBuilder.build(messages: msgs, activities: acts, isThreadLive: true)
        XCTAssertEqual(timeline.count, 6)
        if case .message(let first) = timeline[0] { XCTAssertEqual(first.id, "m1") } else { XCTFail("首条应为用户消息") }
        if case .workSummary(_, let summary, let items) = timeline[1] {
            XCTAssertTrue(summary.contains("1 条命令"))
            XCTAssertTrue(summary.contains("1 个文件"))
            XCTAssertEqual(items.count, 2)
        } else { XCTFail("第二条应为折叠工作摘要") }
        if case .message(let second) = timeline[2] { XCTAssertEqual(second.id, "m2") } else { XCTFail("第三条应为阶段性回复") }
        if case .workSummary(_, _, let tailSettled) = timeline[3] {
            XCTAssertEqual(tailSettled.count, 1)
        } else { XCTFail("第四条应为尾部已完成步骤摘要") }
        if case .reasoningNote(let note) = timeline[4] {
            XCTAssertEqual(note.id, "a4")
        } else { XCTFail("第五条应为最新单条思考") }
        if case .liveStep(let live) = timeline[5] {
            XCTAssertEqual(live.id, "a5")
        } else { XCTFail("末条应为当前真正运行的单条步骤") }

        // 2. Plan / Subagent / Runs 解码与跨机离线降级项目过滤
        let ov = try LifeJSON.decode(T3OverviewResponse.self, from: Data("""
        {
          "ok": true,
          "configured": true,
          "reachable": true,
          "primary_reachable": false,
          "peers": [{"environment_id": "env-mac", "label": "🐝", "connected": true}],
          "projects": [
            {"project_id": "p1", "environment_id": "env-mac", "title": "hibi-ios", "project": "日々"}
          ],
          "threads": []
        }
        """.utf8))
        XCTAssertTrue(ov.reachable)
        XCTAssertFalse(ov.primaryReachable)
        XCTAssertEqual(ov.projectNames(for: "env-mac").first, "日々")

        // 3. APNs / 外部深链直达底栏工坊与对应会话
        let model = HakoniwaModel()
        model.selectedTab = .chat
        let handled = model.handleT3DeepLink(URL(string: "hakoniwa://t3?env=env-mac&thread=t-99")!)
        XCTAssertTrue(handled)
        XCTAssertEqual(model.selectedTab, .workshop)
        XCTAssertEqual(model.activeT3Target?.environmentId, "env-mac")
        XCTAssertEqual(model.activeT3Target?.threadId, "t-99")
    }

    @MainActor
    func testT3Phase4CacheComposePrefillMediaMimeAndLiveActivity() {
        let model = HakoniwaModel(appearanceMode: .light)
        model.owner = true

        // 1. 会话详情 LRU 内存缓存命中、上限淘汰与登出清理
        for idx in 1...22 {
            let d = T3ThreadDetailResponse(meta: T3ThreadSummary(threadId: "th-\(idx)", environmentId: "env-mac", title: "会话 \(idx)"))
            model.cacheT3ThreadDetail(d)
        }
        XCTAssertNil(model.cachedT3ThreadDetail(threadId: "th-1", environmentId: "env-mac"))
        XCTAssertNil(model.cachedT3ThreadDetail(threadId: "th-2", environmentId: "env-mac"))
        XCTAssertEqual(model.cachedT3ThreadDetail(threadId: "th-22", environmentId: "env-mac")?.meta.title, "会话 22")

        // 2. 聊天一键转工坊预填 prompt
        model.presentT3QuickCompose(project: "箱庭", environmentId: "env-mac", initialPrompt: "帮我修一下流式滑动卡顿")
        XCTAssertEqual(model.t3QuickComposeRequest?.project, "箱庭")
        XCTAssertEqual(model.t3QuickComposeRequest?.initialPrompt, "帮我修一下流式滑动卡顿")

        // 3. 视频与文件 MIME 推断
        XCTAssertEqual(T3MediaUploadHelper.inferMimeType(for: URL(fileURLWithPath: "/tmp/rec.MP4")), "video/mp4")
        XCTAssertEqual(T3MediaUploadHelper.inferMimeType(for: URL(fileURLWithPath: "/tmp/clip.mov")), "video/quicktime")

        // 4. 灵动岛工坊状态优先级与空闲自动收岛（复用主干 T3LiveIslandSummary 协议）
        let runSummary = T3LiveIslandSummary(
            waitingCount: 0, runningCount: 1,
            leadProject: "箱庭", leadTitle: "修复流式滑动", leadThreadID: "th-1",
            deepLink: "hakoniwa://t3?thread=th-1"
        )
        let running = LiveActivityController.resolveContentState(
            watchRunning: false, needsAttention: false, herRunning: false,
            focusMode: nil, focusTargetDate: nil,
            t3Summary: runSummary
        )
        XCTAssertEqual(running?.mode, .workshop)
        XCTAssertEqual(running?.isRunning, true)

        let waitSummary = T3LiveIslandSummary(
            waitingCount: 1, runningCount: 1,
            leadProject: "箱庭", leadTitle: "待拍板", leadThreadID: "th-2",
            deepLink: "hakoniwa://t3?thread=th-2"
        )
        let waiting = LiveActivityController.resolveContentState(
            watchRunning: false, needsAttention: false, herRunning: true,
            focusMode: nil, focusTargetDate: nil,
            t3Summary: waitSummary
        )
        XCTAssertEqual(waiting?.mode, .workshop)
        XCTAssertEqual(waiting?.needsAttention, true)

        let idle = LiveActivityController.resolveContentState(
            watchRunning: false, needsAttention: false, herRunning: false,
            focusMode: nil, focusTargetDate: nil,
            t3Summary: nil
        )
        XCTAssertNil(idle)
    }

    @MainActor
    func testSimulatorBlocksAPNsPushRegistrationWhilePreservingEnvDetection() {
        #if targetEnvironment(simulator)
        XCTAssertFalse(APNsPushBridge.isPushRegistrationEnabled, "模拟器必须禁用 APNs 推送注册，杜绝向生产库写入假设备")
        let cacheKey = "apns.cachedDeviceToken.v1"
        let prev = UserDefaults.standard.string(forKey: cacheKey)
        defer {
            if let prev { UserDefaults.standard.set(prev, forKey: cacheKey) }
            else { UserDefaults.standard.removeObject(forKey: cacheKey) }
        }
        UserDefaults.standard.removeObject(forKey: cacheKey)
        APNsPushBridge.shared.didRegisterDeviceToken(Data(repeating: 0xAB, count: 32))
        XCTAssertNil(UserDefaults.standard.string(forKey: cacheKey), "模拟器收到假 token 必须直接早退不落盘、不上报")
        #endif

        // 即使在模拟器中，detectAPNsEnvironment 仍必须保留给单元测试调用
        let devPlist = Data("<?xml version=\"1.0\"?><plist><dict><key>Entitlements</key><dict><key>aps-environment</key><string>development</string></dict></dict></plist>".utf8)
        let prodPlist = Data("<?xml version=\"1.0\"?><plist><dict><key>Entitlements</key><dict><key>aps-environment</key><string>production</string></dict></dict></plist>".utf8)
        XCTAssertEqual(APNsPushBridge.detectAPNsEnvironment(mobileProvisionData: devPlist), "sandbox")
        XCTAssertEqual(APNsPushBridge.detectAPNsEnvironment(mobileProvisionData: prodPlist), "production")
    }

    @MainActor
    func testT3SubagentNavigationStackAndWorkshopGroupingPreferences() {
        let model = HakoniwaModel(appearanceMode: .light)
        let parent = T3ThreadJumpTarget(threadId: "parent-1", environmentId: "env-wsl", title: "主任务")
        let child = T3ThreadJumpTarget(threadId: "child-2", environmentId: "env-wsl", title: "子代理调研")

        model.openT3Thread(parent)
        XCTAssertEqual(model.selectedTab, .workshop)
        XCTAssertEqual(model.t3TargetStack, [parent])
        XCTAssertEqual(model.activeT3Target, parent)

        // 点子代理应压栈而非替换，重复压栈去重，返回弹出回到父会话
        model.openT3Thread(child, push: true)
        model.openT3Thread(child, push: true)
        XCTAssertEqual(model.t3TargetStack, [parent, child])
        XCTAssertEqual(model.activeT3Target, child)

        model.popT3Thread()
        XCTAssertEqual(model.t3TargetStack, [parent])
        XCTAssertEqual(model.activeT3Target, parent)

        // 存在真实项目组时，「随手对话」排到最后且默认折叠；仅剩「随手对话」时照常展开
        let casual = T3ThreadSummary(threadId: "c1", project: "随手对话", title: "问个小问题")
        let realA = T3ThreadSummary(threadId: "a1", project: "箱庭", title: "修工坊栈")
        let realB = T3ThreadSummary(threadId: "b1", project: "年轮", title: "优化检索")
        let groups = T3WorkshopTabView.orderedProjectGroups(from: [casual, realA, realB])
        XCTAssertEqual(groups.map(\.project), ["箱庭", "年轮", "随手对话"])
        XCTAssertTrue(T3WorkshopTabView.isProjectCollapsed("随手对话", hasRealProjects: true, explicitCollapsed: [], casualExpanded: false))
        XCTAssertFalse(T3WorkshopTabView.isProjectCollapsed("随手对话", hasRealProjects: true, explicitCollapsed: [], casualExpanded: true))
        XCTAssertFalse(T3WorkshopTabView.isProjectCollapsed("随手对话", hasRealProjects: false, explicitCollapsed: [], casualExpanded: false))

        let savedRaw = T3WorkshopTabView.serializeCollapsedProjects(["年轮", "箱庭"])
        XCTAssertEqual(T3WorkshopTabView.parseCollapsedProjects(savedRaw), ["年轮", "箱庭"])

        // 模型与思考档位超短标签
        let carbon = T3ThreadSummary(threadId: "m1", title: "t", model: "gemini-4-carbon-high")
        XCTAssertEqual(carbon.compactModelBadge, "4 Carbon · High")
        let flash = T3ThreadSummary(threadId: "m2", title: "t", model: "gemini-3.8-flash", modelOptions: ["thought_level": "high"])
        XCTAssertEqual(flash.compactModelBadge, "3.8 Flash · High")
        let opus = T3ThreadSummary(threadId: "m3", title: "t", model: "claude-opus-4-6", modelOptions: ["effort": "max"])
        XCTAssertEqual(opus.compactModelBadge, "Opus 4.6 · Max")
    }

    @MainActor
    func testDeepLinkUnificationDecisionHighlightAndOpenThreadSwitchesToChat() async {
        let model = HakoniwaModel(appearanceMode: .light)
        model.selectedTab = .workshop
        model.morePath = [.projects]
        model.activeChatSpacePeek = .economy
        model.activeT3FullWorkbench = T3ThreadJumpTarget(threadId: "t1", environmentId: "env-1", openFullWorkbench: true)
        model.activeSanctuarySlug = "demo"
        let beforeDismissTick = model.modalDismissTick

        // hakoniwa://desk?item=42 收起所有模态层、切到今天页并精准归一化高亮 ID
        let handled = model.handleDeepLink(URL(string: "hakoniwa://desk?item=42")!)
        XCTAssertTrue(handled)
        XCTAssertEqual(model.selectedTab, .today)
        XCTAssertTrue(model.stagePath.isEmpty)
        XCTAssertEqual(model.highlightedDecisionID, "butler:42")
        XCTAssertNil(model.activeChatSpacePeek)
        XCTAssertNil(model.activeT3FullWorkbench)
        XCTAssertNil(model.activeSanctuarySlug)
        XCTAssertEqual(model.modalDismissTick, beforeDismissTick + 1)

        // 支持 ws: 前缀映射到 handoff: 以及 onOpenDecision 直传
        XCTAssertEqual(HakoniwaModel.normalizeDecisionHighlightID("ws:9"), "handoff:9")
        model.openDecisionFromNotification(id: "draft:7")
        XCTAssertEqual(model.selectedTab, .today)
        XCTAssertEqual(model.highlightedDecisionID, "draft:7")

        // 从任意 Tab/二级页显式 openThread 必须切回对话页并清空 morePath；quiet 后台刷新不抢页签
        model.selectedTab = .workshop
        model.morePath = [.economy]
        await model.openThread(77, quiet: true)
        XCTAssertEqual(model.selectedTab, .workshop, "quiet 静默加载不应打断用户当前浏览的页签")

        await model.openThread(88)
        XCTAssertEqual(model.selectedTab, .chat)
        XCTAssertTrue(model.morePath.isEmpty)
        XCTAssertEqual(model.currentThread?.id, 88)
    }

    @MainActor
    func testVoiceDictationMergeCancelAndPreserveManualEdits() {
        XCTAssertEqual(SpaceComposerBar.mergeDictation(base: "", spoken: "明天九点开会"), "明天九点开会")
        XCTAssertEqual(SpaceComposerBar.mergeDictation(base: "提醒我", spoken: "买牛奶"), "提醒我 买牛奶")

        // 停录回填供改字，且若用户已手改文本绝不覆盖
        let stoppedNormal = SpaceComposerBar.resolveDictationStop(
            currentDraft: "提醒我 买牛",
            baseDraft: "提醒我",
            lastApplied: "提醒我 买牛",
            finalSpoken: "买牛奶"
        )
        XCTAssertEqual(stoppedNormal, "提醒我 买牛奶")

        let stoppedAfterEdit = SpaceComposerBar.resolveDictationStop(
            currentDraft: "提醒我 买豆浆",
            baseDraft: "提醒我",
            lastApplied: "提醒我 买牛",
            finalSpoken: "买牛奶"
        )
        XCTAssertEqual(stoppedAfterEdit, "提醒我 买豆浆", "用户口述途中手改的文字绝不能被最终转写粗暴覆盖")

        // 取消口述丢弃本次转写还原旧草稿；若用户手改过则保留手改稿
        let cancelledNormal = SpaceComposerBar.resolveDictationCancel(
            currentDraft: "提醒我 买牛奶",
            baseDraft: "提醒我",
            lastApplied: "提醒我 买牛奶",
            livePartial: "买牛奶"
        )
        XCTAssertEqual(cancelledNormal, "提醒我")

        let cancelledAfterEdit = SpaceComposerBar.resolveDictationCancel(
            currentDraft: "我自己改过的句子",
            baseDraft: "提醒我",
            lastApplied: "提醒我 买牛奶",
            livePartial: "买牛奶"
        )
        XCTAssertEqual(cancelledAfterEdit, "我自己改过的句子")
    }

    @MainActor
    func testWatchQuestionCardDispatchAndDimHoldRule() throws {
        let model = HakoniwaModel(appearanceMode: .light)
        let raw = Data("""
        {
          "pending": [
            {
              "id": 101,
              "title": "今晚几点去实验室？",
              "action": {
                "type": "inquire",
                "options": [
                  {"label": "晚饭后过去"},
                  {"label": "明天上午再去", "recommended": true}
                ]
              }
            },
            {
              "id": 102,
              "title": "只问不带选项的问题",
              "action": { "type": "inquire" }
            },
            {
              "id": 103,
              "title": "把这封快递邮件归档",
              "action": { "type": "archive_mail" }
            }
          ]
        }
        """.utf8)
        model.decide = try LifeJSON.decode(SpaceDecideSnapshot.self, from: raw)

        XCTAssertEqual(model.resolveWatchButlerAction(id: 101), .reply(answer: "明天上午再去"))
        XCTAssertEqual(model.resolveWatchButlerAction(id: 102), .reply(answer: "只问不带选项的问题"))
        XCTAssertEqual(model.resolveWatchButlerAction(id: 103), .decide(decision: "accept"))
        XCTAssertEqual(model.resolveWatchButlerAction(id: 999), .decide(decision: "accept"))

        // 手表垂腕暗屏保护：录音中、发送等回复中、或刚收到回复 60s 内不弹回表盘
        let now = Date()
        XCTAssertTrue(WatchRaiseToSpeakEngine.shouldKeepControlPageOnDim(isCapturing: true, isSending: false, lastReplyReceivedAt: nil, now: now))
        XCTAssertTrue(WatchRaiseToSpeakEngine.shouldKeepControlPageOnDim(isCapturing: false, isSending: true, lastReplyReceivedAt: nil, now: now))
        XCTAssertTrue(WatchRaiseToSpeakEngine.shouldKeepControlPageOnDim(isCapturing: false, isSending: false, lastReplyReceivedAt: now.addingTimeInterval(-25), now: now))
        XCTAssertFalse(WatchRaiseToSpeakEngine.shouldKeepControlPageOnDim(isCapturing: false, isSending: false, lastReplyReceivedAt: now.addingTimeInterval(-65), now: now))
        XCTAssertFalse(WatchRaiseToSpeakEngine.shouldKeepControlPageOnDim(isCapturing: false, isSending: false, lastReplyReceivedAt: nil, now: now))
    }
}
