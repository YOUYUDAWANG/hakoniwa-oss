import SwiftUI
import XCTest
@testable import Hibi

/// 设计验收：用真实后端合同样例把旗舰改版后的各个页面与三态外观（浅暖纸白 / 暖黑 / 壁纸）摆出来截图验收。
@MainActor
final class DesignShotTests: XCTestCase {
    private var outDir: String { ProcessInfo.processInfo.environment["HK_SHOT_DIR"] ?? "" }
    private var wallDir: String { ProcessInfo.processInfo.environment["HK_WALL_DIR"] ?? "" }

    private func capture<V: View>(_ name: String, _ view: V, settle: TimeInterval = 0.8) {
        guard let scene = UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene }).first else { return }
        let window = UIWindow(windowScene: scene)
        window.rootViewController = UIHostingController(rootView: view)
        window.makeKeyAndVisible()
        RunLoop.main.run(until: Date().addingTimeInterval(settle))
        let done = "\(outDir)/\(name).done"
        FileManager.default.createFile(atPath: "\(outDir)/\(name).ready", contents: Data())
        let deadline = Date().addingTimeInterval(4)
        while !FileManager.default.fileExists(atPath: done), Date() < deadline {
            RunLoop.main.run(until: Date().addingTimeInterval(0.05))
        }
        if !FileManager.default.fileExists(atPath: done) {
            let image = UIGraphicsImageRenderer(bounds: window.bounds).image { _ in
                window.drawHierarchy(in: window.bounds, afterScreenUpdates: true)
            }
            try? image.pngData()?.write(to: URL(fileURLWithPath: "\(outDir)/\(name)-view.png"))
        }
        window.isHidden = true
        window.rootViewController = nil
    }

    private func root(_ life: HakoniwaModel, _ model: AppModel) -> some View {
        RootView()
            .environmentObject(model)
            .environment(life)
            .environmentObject(model.store)
            .environmentObject(model.recorder)
            .environmentObject(model.watch)
    }

    private func wall(_ name: String) -> UIImage? { UIImage(contentsOfFile: "\(wallDir)/\(name).webp") }

    private func fixtureLife(mode: HakoniwaAppearanceMode, wallpaper: String? = nil) throws -> HakoniwaModel {
        let suite = "shots.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        let life = HakoniwaModel(
            deferStore: PhoneDeskDeferStore(defaults: defaults),
            appearanceMode: mode
        )
        life.owner = true
        life.availableModels = ["slot/chat", "claude-opus-4-6", "claude-sonnet-4-6", "gemini-3.8-flash-high", "grok-4.7-xhigh"]
        life.defaultModel = "slot/chat"
        life.defaultModelMeta = ChatDefaultModelMeta(
            managed: true,
            resolvedModel: "claude-opus-4-6",
            displayName: "默认 · claude-opus-4-6",
            fallbacks: ["gemini-4-argon", "grok-4.7-xhigh"]
        )
        life.selectedModel = "slot/chat"
        life.wallpaperImage = wallpaper.flatMap(wall)
        life.her = try LifeJSON.decode(HerPresence.self, from: Data(#"{"online": true, "line": ""}"#.utf8))
        life.herSide = try LifeJSON.decode(HerSideSnapshot.self, from: Data("""
        {
          "her": {"online": true, "busy": true, "line": ""},
          "tasks": [
            {"id": "t-1", "title": "整理煤炉近 30 天发货记录", "status": "running", "detail": "已核对 17/19 笔"}
          ],
          "remembers": [
            {"id": 1, "title": "跟进煤炉立牌买家签收", "next_look": "今晚 20:00", "waiting_for": "物流送达", "status": "open", "here": true},
            {"id": 2, "title": "核对早稻田组会 PPT 定稿", "next_look": "明早 09:00", "waiting_for": "你确认第 4 页数据", "status": "open", "here": false}
          ],
          "remembers_total": 2,
          "made": [{"kind": "page", "slug": "split-calc", "name": "代购汇率分账器", "at": "2026-11-23"}]
        }
        """.utf8))
        let main = ChatThreadSummary(id: 1, title: "虹夏", preview: "好，14:30 提醒你，草稿我也准备好了。", unread: false, pin: "main")
        life.pinnedThreads = [main]
        life.currentThread = main
        life.threads = [
            ChatThreadSummary(id: 2, title: "立牌运费怎么算", preview: "按雅玛多宅急便 60 尺寸算最省事", unread: true),
            ChatThreadSummary(id: 3, title: "周报草稿", preview: "已经整理好三点结论，可以直接贴给导师"),
        ]
        life.unreadThreads = 1
        life.messages = try LifeJSON.decode([ChatMessage].self, from: Data("""
        [
          {"id": 1, "role": "user", "created_at": "2026-11-22T22:10:00+09:00", "parts": [{"type": "text", "text": "帮我看下今天有什么要盯的"}], "status": "done"},
          {"id": 2, "parent_id": 1, "role": "assistant", "speaker": "nijika", "created_at": "2026-11-22T22:10:15+09:00", "parts": [
            {"type": "tool", "label": "看日程 · 翻邮箱", "ok": true, "steps": [{"label": "看日程", "ok": true}, {"label": "翻邮箱", "ok": true}]},
            {"type": "text", "text": "下午三点有**导师面谈**，地点在 63 号馆。\\n- 一封煤炉发货提醒已收好\\n- 立牌包裹今晚 21 点截单"}
          ], "status": "done"},
          {"id": 3, "role": "user", "created_at": "2026-11-23T09:12:00+09:00", "parts": [{"type": "text", "text": "帮我拟一封回信给及川老师，确认下午三点"}], "status": "done"},
          {"id": 4, "parent_id": 3, "role": "assistant", "speaker": "nijika", "created_at": "2026-11-23T09:12:18+09:00", "parts": [
            {"type": "text", "text": "草稿写好了，确认没问题我就直接发出去："},
            {"type": "items", "items": [{"id": 501, "title": "设置了 14:30 面谈提醒", "state": "done", "can_undo": true}]},
            {"type": "widget", "id": "w-mail", "prompt": "给及川先生发送「周四面谈的时间」？", "help_text": "正文：先生、本日15時でよろしくお願いいたします。", "options": [{"label": "确认发送", "value": "send", "style": "primary"}, {"label": "再改改", "value": "edit"}], "state": "open"}
          ], "status": "done"}
        ]
        """.utf8))
        life.hasMoreMessages = true
        life.spaceDesk = try LifeJSON.decode(SpaceDeskSnapshot.self, from: Data("""
        {
          "ok": true, "version": 7,
          "reason_note": "今晚只把立牌寄掉就行，别的我先替你压着。",
          "curated_by": "nijika", "reason_hidden": false,
          "awaiting_handoffs": [{"id": 88, "deliverable_id": 88, "title": "修歌词动效", "task_title": "修听歌页歌词换句时的抖动", "files_count": 2, "coder_label": "Grok", "checks_words": "检查通过", "nijika_note": "我看过了，换句不再跳，可以上线。", "state_short": "等你验收", "can_discard": true, "diff_stat": "+42 -18"}],
          "manifest": {
            "lead_compass": {"id": "lead-1", "kicker": "今天的主线", "title": "寄出立牌包裹", "why_now": "便利店今晚 21 点截单。", "half_step": "面单已经填好放在草稿里了。"},
            "curated_cards": [{"id": "card-a", "badge": "煤炉", "title": "核对煤炉库存", "summary": "两件待补，其中一件已经有人问价。"}]
          }
        }
        """.utf8))
        life.decide = try LifeJSON.decode(SpaceDecideSnapshot.self, from: Data("""
        {
          "pending": [
            {"id": 9001, "key": "t3:wait", "kind": "工坊待定", "title": "MacBook 上的箱庭会话等你确认空间入口", "did": "把 T3 工坊与项目集合放在一处，不动四格底栏。", "options": [{"label": "集合放进项目与工坊", "does": "accept", "recommended": true}], "action": {"type": "t3_respond", "environment_id": "env-mac", "thread_id": "t-ios-1"}},
            {"id": 9002, "key": "diary:dup", "kind": "整理", "title": "两篇重复的日记，建议留完整那篇", "did": "比对过了，内容九成重合。", "options": [{"label": "留完整那篇", "does": "accept", "recommended": true}], "action": {"type": "none"}}
          ],
          "cards": [],
          "drafts": [{"id": 77, "subject": "周四面谈的时间", "to": ["及川先生 <sensei@example.com>"], "cc": [], "why": "答复面谈", "body": "先生\\n15時でお願いします。"}],
          "mail_todo": [{"id": "31", "domain": "教务处", "action": "提交研究伦理电子签字页", "summary": "周五前需提交电子签字页", "due": "周五前"}],
          "promises": [{"id": 41, "person": "煤炉买家", "what": "今晚把立牌包裹送到罗森", "in_days": 0}]
        }
        """.utf8))
        life.companionPulse = try LifeJSON.decode(CompanionPulse.self, from: Data("""
        {
          "upcoming_schedule": [
            {"id": "e1", "title": "及川研组会汇报", "start_at": "2026-11-23T15:00:00+09:00", "all_day": false, "location": "早稻田 63 号馆"},
            {"id": "e2", "title": "罗森寄出立牌包裹", "start_at": "2026-11-23T19:30:00+09:00", "all_day": false, "location": "高田马场站前"}
          ],
          "nijika_thoughts": [
            {"id": "th-1", "text": "你最近算拼团汇率总要翻计算器，顺手把小工具改轻了一版。", "at": "今天 08:40"},
            {"id": "th-2", "text": "下周降温很快，晚归记得带外套。", "at": "昨晚 22:30"}
          ]
        }
        """.utf8))
        life.calendarSnapshot = try LifeJSON.decode(PanoramicCalendarResponse.self, from: Data("""
        {
          "today": "2026-11-23",
          "month": "2026-11",
          "selected_date": "2026-11-23",
          "cells": [
            {"date": "2026-11-16", "day": 16, "in_month": true, "event_count": 1, "marker_count": 0},
            {"date": "2026-11-17", "day": 17, "in_month": true, "event_count": 0, "marker_count": 1},
            {"date": "2026-11-18", "day": 18, "in_month": true, "event_count": 2, "marker_count": 0},
            {"date": "2026-11-19", "day": 19, "in_month": true, "event_count": 1, "marker_count": 0},
            {"date": "2026-11-20", "day": 20, "in_month": true, "event_count": 0, "marker_count": 1},
            {"date": "2026-11-21", "day": 21, "in_month": true, "event_count": 1, "marker_count": 0},
            {"date": "2026-11-22", "day": 22, "in_month": true, "event_count": 2, "marker_count": 1},
            {"date": "2026-11-23", "day": 23, "in_month": true, "is_today": true, "event_count": 2, "marker_count": 1},
            {"date": "2026-11-24", "day": 24, "in_month": true, "event_count": 1, "marker_count": 1},
            {"date": "2026-11-25", "day": 25, "in_month": true, "event_count": 0, "marker_count": 0},
            {"date": "2026-11-26", "day": 26, "in_month": true, "event_count": 1, "marker_count": 0},
            {"date": "2026-11-27", "day": 27, "in_month": true, "event_count": 0, "marker_count": 1},
            {"date": "2026-11-28", "day": 28, "in_month": true, "event_count": 2, "marker_count": 0},
            {"date": "2026-11-29", "day": 29, "in_month": true, "event_count": 0, "marker_count": 0}
          ],
          "selected_detail": {
            "date": "2026-11-23",
            "events": [
              {"id": "e1", "title": "及川研组会汇报", "start_at": "2026-11-23T15:00:00+09:00", "location": "早稻田 63 号馆"},
              {"id": "e2", "title": "罗森寄出立牌包裹", "start_at": "2026-11-23T19:30:00+09:00", "location": "高田马场站前"}
            ],
            "markers": [{"kind": "deadline", "title": "煤炉发货截止", "badge": "21:00"}]
          },
          "agenda_7d": [
            {"date": "2026-11-23", "rel_label": "今天", "weekday_label": "周一", "is_today": true, "events": [{"id": "e1", "title": "及川研组会汇报", "start_at": "2026-11-23T15:00:00+09:00"}], "markers": []},
            {"date": "2026-11-24", "rel_label": "明天", "weekday_label": "周二", "is_today": false, "events": [{"id": "e3", "title": "日语论文一对一修改", "start_at": "2026-11-24T13:30:00+09:00"}], "markers": [{"kind": "mail", "title": "回复教务处邮件"}]}
          ]
        }
        """.utf8))
        life.observatory = try LifeJSON.decode(ObservatorySnapshot.self, from: Data("""
        {
          "personal_finance": {
            "month_spent": 48200, "budget_total": 120000, "budget_remaining": 71800, "currency": "JPY",
            "daily_series": [
              {"date": "2026-11-16", "amount": 2400}, {"date": "2026-11-17", "amount": 6100},
              {"date": "2026-11-18", "amount": 3200}, {"date": "2026-11-19", "amount": 4800},
              {"date": "2026-11-20", "amount": 1900}, {"date": "2026-11-21", "amount": 5890},
              {"date": "2026-11-22", "amount": 3100}
            ],
            "categories": [
              {"name": "餐饮", "amount": 22000, "currency": "JPY", "ratio": 0.456},
              {"name": "交通出行", "amount": 11800, "currency": "JPY", "ratio": 0.245},
              {"name": "日用订阅", "amount": 8600, "currency": "JPY", "ratio": 0.178}
            ],
            "recent_items": [
              {"id": 1, "date": "2026-11-22", "merchant": "松屋 高田马场", "category": "餐饮", "amount": 890, "currency": "JPY"},
              {"id": 2, "date": "2026-11-21", "merchant": "Suica 充值", "category": "交通出行", "amount": 5000, "currency": "JPY"},
              {"id": 3, "date": "2026-11-20", "merchant": "7-Eleven 早稻田", "category": "日用订阅", "amount": 1240, "currency": "JPY"}
            ]
          },
          "books": {
            "daigou": {"count": 8, "paid_by_currency": {"JPY": 42800}, "back_by_currency": {"JPY": 35000}, "outstanding_by_currency": {"JPY": 7800}},
            "partner": {"book": "合伙卡牌", "currency": "JPY", "profit_jpy": 26500, "received_30d": 84000, "orders_30d": 5, "spent_30d": 57500},
            "own": {"book": "自营生意", "currency": "JPY", "received_30d": 186000, "orders_30d": 19, "spent_30d": 121800}
          },
          "mercari_studio": {
            "received_30d": 186000, "purchases_30d": 121800, "in_transit_total": 38500, "settled_count": 19,
            "daily_series": [
              {"date": "2026-11-18", "amount": 18500}, {"date": "2026-11-19", "amount": 9200},
              {"date": "2026-11-20", "amount": 24000}, {"date": "2026-11-21", "amount": 14600},
              {"date": "2026-11-22", "amount": 31200}
            ],
            "funnel": [
              {"stage": "awaiting_shipment", "label": "待发货", "count": 2, "amount": 12400},
              {"stage": "in_transit", "label": "在途", "count": 5, "amount": 38500},
              {"stage": "settled", "label": "近30天已落袋", "count": 19, "amount": 186000}
            ]
          },
          "projects_momentum": [
            {
              "id": "hakoniwa", "slug": "hakoniwa", "name": "箱庭",
              "status_label": "持续推进", "activity_label": "今天活跃",
              "milestone": "手机端旗舰改版与全空间补齐",
              "active_days_7d": 7, "deliverables_7d": 5, "awaiting_count": 1,
              "series": [
                {"date": "11-17", "count": 3}, {"date": "11-18", "count": 5},
                {"date": "11-19", "count": 4}, {"date": "11-20", "count": 7},
                {"date": "11-21", "count": 6}, {"date": "11-22", "count": 9},
                {"date": "11-23", "count": 8}
              ]
            },
            {
              "id": "buyna", "slug": "buyna", "name": "Buyna 官网",
              "status_label": "稳定迭代", "activity_label": "昨天活跃",
              "milestone": "测试站三语视觉验收",
              "active_days_7d": 5, "deliverables_7d": 2, "awaiting_count": 0,
              "series": [
                {"date": "11-17", "count": 1}, {"date": "11-18", "count": 2},
                {"date": "11-19", "count": 0}, {"date": "11-20", "count": 4},
                {"date": "11-21", "count": 3}, {"date": "11-22", "count": 2},
                {"date": "11-23", "count": 1}
              ]
            }
          ]
        }
        """.utf8))
        life.reviewDate = "2026-11-22"
        life.dayPage = try LifeJSON.decode(DayPageResponse.self, from: Data("""
        {
          "frozen": true, "version": 2,
          "page": {
            "date": "2026-11-22", "weekday": "周日",
            "summary": "下午在研究室把实验数据过了一遍，晚上顺手把手机端对话和经济页重新梳顺。",
            "words": [{"at": "21:10", "text": "箱庭手机端改成暖纸白和字浮画上顺手很多", "where": "家"}],
            "journal": [{"body": "下午去了研究室，晚上把箱庭的对话脉络和图表重新理顺了一遍。", "mood": "踏实"}],
            "places": [{"name": "早稻田 63 号馆", "area": "西早稻田", "arrived": "14:00", "departed": "17:30"}],
            "music": {"plays": 18, "top": [{"title": "Nevermore", "artist": "结束乐队", "times": 4}]},
            "money": {"totals": {"支出": {"JPY": 2480}}, "items": [{"id": 1, "merchant": "松屋 高田马场", "amount": 890, "currency": "JPY", "category": "餐饮"}]},
            "made": [{"project": "箱庭", "title": "重构经济 4 本账与复盘四工作台"}],
            "unavailable": {}
          }
        }
        """.utf8))
        life.rhythmReview = try LifeJSON.decode(RhythmReviewResponse.self, from: Data("""
        {
          "date": "2026-11-22",
          "selected_day": {
            "score_pct": 88,
            "nijika_note": "昨晚睡得比前两天稳，今天在研究室专注了四个多小时。",
            "rings": {
              "focus": {"label": "专注", "measured": true, "pct": 86, "value_display": "4.3 h", "target_display": "5 h"},
              "sleep": {"label": "睡眠", "measured": true, "pct": 92, "value_display": "7.4 h", "target_display": "8 h"},
              "walk": {"label": "步数", "measured": true, "pct": 90, "value_display": "8,940", "target_display": "10,000"}
            },
            "vitals": [
              {"label": "静息心率", "value": "58 bpm"},
              {"label": "HRV 恢复", "value": "62 ms"}
            ]
          },
          "series": [
            {"date": "2026-11-16", "label": "11-16", "sleep_hours": 6.8, "steps": 7200},
            {"date": "2026-11-17", "label": "11-17", "sleep_hours": 7.1, "steps": 8100},
            {"date": "2026-11-18", "label": "11-18", "sleep_hours": 6.5, "steps": 6400},
            {"date": "2026-11-19", "label": "11-19", "sleep_hours": 7.6, "steps": 9300},
            {"date": "2026-11-20", "label": "11-20", "sleep_hours": 7.2, "steps": 8500},
            {"date": "2026-11-21", "label": "11-21", "sleep_hours": 7.9, "steps": 10200},
            {"date": "2026-11-22", "label": "11-22", "sleep_hours": 7.4, "steps": 8940}
          ]
        }
        """.utf8))
        life.mailbox = try LifeJSON.decode(MailboxListResponse.self, from: Data("""
        {
          "filter": "useful",
          "accounts": [
            {"email": "me@example.com", "kind": "gmail", "needs_reauth": false},
            {"email": "s@example.com", "kind": "gmail", "needs_reauth": false}
          ],
          "messages": [
            {"id": "m1", "subject": "周四组会汇报顺序确认", "from": "及川先生 <sensei@example.com>", "date": "2026-11-23", "snippet": "下午三点请带上周的实验对比图。", "unread": true},
            {"id": "m2", "subject": "【煤炉】买家已完成付款，请尽快发货", "from": "Mercari <user@example.com>", "date": "2026-11-22", "snippet": "立牌套装（已付款，截止 11/24）", "unread": false}
          ]
        }
        """.utf8))
        life.sanctuaryCreations = try LifeJSON.decode([SanctuaryCreation].self, from: Data("""
        [
          {"id": 1, "slug": "split-calc", "kind": "mini_tool", "title": "代购汇率分账器", "nijika_words": "帮你算拼团分摊运费的小工具，顺手做了一版。", "version": 3, "pinned": true, "heart": true, "seen": false},
          {"id": 2, "slug": "breathing-timer", "kind": "mini_tool", "title": "三分钟离屏透气", "nijika_words": "盯屏幕太久的时候点一下。", "version": 1, "pinned": false, "heart": false, "seen": true}
        ]
        """.utf8))
        life.t3Overview = try Self.makeT3OverviewFixture()
        return life
    }

    private static func makeT3OverviewFixture() throws -> T3OverviewResponse {
        try LifeJSON.decode(T3OverviewResponse.self, from: Data("""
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
              {"provider": "antigravity_hifumi", "label": "AGY·hifumi", "state": "ready", "today_ok": 9},
              {"provider": "grok", "label": "Grok", "state": "ready", "today_ok": 6},
              {"provider": "cursor-cli", "label": "Cursor", "state": "cooling", "cooldown_remaining": "4m"}
            ]
          },
          "threads": [
            {
              "thread_id": "t-ios-1",
              "environment_id": "env-mac",
              "environment_label": "🐝",
              "project": "箱庭",
              "title": "把 T3 工作台双层集成进箱庭 iPhone App",
              "status": "waiting",
              "settled": false,
              "branch": "feat/ios-t3-workbench",
              "provider_label": "AGY·hifumi",
              "pending_request": {
                "request_id": "req-1",
                "prompt": "入口集合放进「项目与工坊」还是单独拆一行？",
                "options": ["集合放进项目与工坊", "单独拆一行"]
              },
              "updated_at": "2026-11-27T11:29:50Z"
            },
            {
              "thread_id": "t-wsl-2",
              "environment_id": "env-wsl",
              "environment_label": "WSL T3",
              "project": "箱庭",
              "title": "自进化 · 箱庭 · 工坊子任务口径统一",
              "status": "running",
              "settled": false,
              "is_dispatch": true,
              "branch": "evolve/hakoniwa-workshop",
              "provider_label": "Grok",
              "latest_message": "已完成三机投影与 %3A 路由转义回归测试，正在校验门禁。",
              "updated_at": "2026-11-27T11:28:10Z"
            },
            {
              "thread_id": "t-oci-3",
              "environment_id": "env-oci",
              "environment_label": "oci-macmini-services",
              "project": "年轮",
              "title": "补齐 pgvector 索引巡检指标",
              "status": "completed",
              "settled": false,
              "branch": "fix/nenrin-index-stats",
              "provider_label": "Cursor",
              "latest_message": "巡检指标已接入 /health/deep，全部单测通过。",
              "updated_at": "2026-11-27T10:40:00Z"
            }
          ]
        }
        """.utf8))
    }

    func testMixedQuestionnaireSheet() throws {
        guard !outDir.isEmpty else { throw XCTSkip("仅在请求设计截图时运行") }
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "MixedQuestionnaire", withExtension: "json"))
        struct Sample: Decodable { let card: ChatPart }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let sample = try decoder.decode(Sample.self, from: Data(contentsOf: url))
        capture("mixed-questionnaire", ChatQuestionSheet(card: sample.card) { _ in })
    }

    /// 单窗口连续回放，供模拟器录屏检查气泡、流式换行和工坊换组；不连接真实服务。
    func testMotionPreview() throws {
        guard ProcessInfo.processInfo.environment["HK_MOTION_PREVIEW"] == "1" else { return }
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let life = try fixtureLife(mode: .light)
        let window = UIWindow(windowScene: scene)
        window.rootViewController = UIHostingController(rootView: root(life, AppModel()))
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        func advance(_ seconds: Double) { RunLoop.main.run(until: Date().addingTimeInterval(seconds)) }
        advance(1)
        life.messages.append(ChatMessage(id: -1, role: "user", parts: [ChatPart(type: "text", text: "接下来呢？")],
                                         status: "done", createdAt: ISO8601DateFormatter().string(from: Date())))
        life.liveTurn = ChatLiveState(assistantID: 1, threadID: 1)
        advance(0.6)
        for line in ["先核对时间。", "下午三点，在 63 号馆。", "带上实验数据。", "晚上九点前寄出包裹。"] {
            life.liveTurn?.text += line + "\n"
            advance(0.35)
        }
        life.selectedTab = .today
        advance(1)
        life.selectedTab = .workshop
        advance(1)
        if let i = life.t3Overview?.threads.firstIndex(where: { $0.priority == .live }) {
            life.t3Overview?.threads[i].status = "waiting"
        }
        advance(1)
        life.selectedTab = .today
        advance(1.5)
    }

    func testShots() throws {
        guard !outDir.isEmpty else { return }
        try FileManager.default.createDirectory(atPath: outDir, withIntermediateDirectories: true)
        let model = AppModel()

        // 1. 三态主对话（浅暖纸白 / 暖黑 / 浮字壁纸）
        capture("01-chat-light", root(try fixtureLife(mode: .light), model))
        capture("02-chat-dark", root(try fixtureLife(mode: .dark), model))
        capture("03-chat-wallpaper", root(try fixtureLife(mode: .wallpaper, wallpaper: "os_wall_04_night_lofi"), model))

        // 2. 箱庭三格核心标签（聊天 / 今天 / 工坊）
        let todayLight = try fixtureLife(mode: .light)
        todayLight.selectedTab = .today
        capture("04-today-light", root(todayLight, model))

        let todayDark = try fixtureLife(mode: .dark)
        todayDark.selectedTab = .today
        capture("04b-today-dark", root(todayDark, model))

        let workshopPreview = try fixtureLife(mode: .light)
        workshopPreview.t3Overview = try Self.makeT3OverviewFixture()
        workshopPreview.selectedTab = .workshop
        capture("06-workshop-light", root(workshopPreview, model))

        // 3. 精简 3 格虹夏中控页（她在忙什么 + SOUL/记忆双卡 + 手表与设备）
        let profileTasksLife = try fixtureLife(mode: .light)
        capture(
            "07-profile-tasks",
            NijikaProfileSheet(initialTab: .tasks)
                .environmentObject(model)
                .environment(profileTasksLife)
                .environmentObject(model.recorder)
                .environmentObject(model.watch)
                .environment(\.hkPalette, profileTasksLife.palette)
        )
        let profileSoulLife = try fixtureLife(mode: .light)
        capture(
            "07b-profile-soul-memory",
            NijikaProfileSheet(initialTab: .soulMemory)
                .environmentObject(model)
                .environment(profileSoulLife)
                .environmentObject(model.recorder)
                .environmentObject(model.watch)
                .environment(\.hkPalette, profileSoulLife.palette)
        )

        // 4. 左侧圆角卡片抽屉 & 圆角设置弹窗
        let drawerLife = try fixtureLife(mode: .light)
        capture(
            "08-drawer-light",
            RootView(initialDrawerOpen: true)
                .environmentObject(model)
                .environment(drawerLife)
                .environmentObject(model.store)
                .environmentObject(model.recorder)
                .environmentObject(model.watch)
        )
        let settingsLife = try fixtureLife(mode: .light)
        capture(
            "09-settings-light",
            SettingsView()
                .environmentObject(model)
                .environment(settingsLife)
                .environmentObject(model.store)
                .environmentObject(model.recorder)
                .environmentObject(model.watch)
                .environment(\.hkPalette, settingsLife.palette)
        )

        // 5. 模型选择浮层验收
        let modelPickerLife = try fixtureLife(mode: .light)
        let switchedLife = try fixtureLife(mode: .light)
        switchedLife.selectedModel = "claude-sonnet-4-6"
        switchedLife.chatEffort = .deep
        capture("11b-chat-model-switched", root(switchedLife, model))
        switchedLife.currentThread = ChatThreadSummary(id: 2, title: "立牌运费到底按哪个尺寸算最省钱", unread: false)
        capture("11c-side-thread-model-switched", root(switchedLife, model))
        switchedLife.chatEffort = .auto
        switchedLife.selectedModel = ""
        capture(
            "11-model-picker-light",
            ChatModelPickerSheet()
                .environment(modelPickerLife)
                .environment(\.hkPalette, modelPickerLife.palette)
        )

        // 6. 二级重空间全屏推入验收（账本 / 复盘 / 项目）
        for (idx, kind) in [MuseSpaceKind.economy, .review, .projects].enumerated() {
            let spaceLife = try fixtureLife(mode: idx % 2 == 0 ? .light : .dark)
            spaceLife.morePath = [kind]
            capture(String(format: "10-space-%02d-%@", idx + 1, kind.rawValue), root(spaceLife, model))
        }

        // 7. 聊天内嵌图片 + 「去画桌看看」胶囊 + 顶底悬浮栏完整性 + 原位看图层 + 画桌网格验收
        let imgChatLife = try fixtureLife(mode: .light)
        let sampleArt = wall("os_wall_04_night_lofi") ?? UIGraphicsImageRenderer(size: CGSize(width: 900, height: 1400)).image { ctx in
            UIColor(red: 0.94, green: 0.78, blue: 0.56, alpha: 1).setFill()
            ctx.fill(CGRect(x: 0, y: 0, width: 900, height: 1400))
        }
        imgChatLife.seedCachedOwnImage(sampleArt, forPath: "/api/atelier/images/1803/image")
        imgChatLife.seedCachedOwnImage(sampleArt, forPath: "/api/atelier/images/1804/image")
        imgChatLife.messages = try LifeJSON.decode([ChatMessage].self, from: Data("""
        [
          {"id": 11, "role": "user", "created_at": "2026-11-27T05:55:00+09:00", "parts": [{"type": "text", "text": "可以发一张可以给我的 iphone17pro 当壁纸的吗"}], "status": "done"},
          {"id": 12, "parent_id": 11, "role": "assistant", "speaker": "nijika", "created_at": "2026-11-27T05:56:00+09:00", "parts": [
            {"type": "text", "text": "换到清晨的下北泽坡道啦，天空留给锁屏时钟：\\n\\n![下北泽锁屏壁纸](/api/atelier/images/1803/image)"},
            {"type": "goto", "page": "atelier", "label": "画桌"}
          ], "status": "done"}
        ]
        """.utf8))
        capture("12-chat-image-and-bottom", root(imgChatLife, model))

        let lightboxLife = try fixtureLife(mode: .light)
        lightboxLife.presentLightbox(image: sampleArt, title: "下北泽锁屏壁纸", sourcePath: "/api/atelier/images/1803/image")
        capture("13-lightbox-fullscreen", root(lightboxLife, model))

        let atelierLife = try fixtureLife(mode: .light)
        atelierLife.seedCachedOwnImage(sampleArt, forPath: "/api/atelier/images/1803/image")
        atelierLife.seedCachedOwnImage(sampleArt, forPath: "/api/atelier/images/1804/image")
        atelierLife.atelierImages = [
            AtelierResultItem(id: 1803, title: "下北泽清晨坡道", width: 1024, height: 1536, url: "/api/atelier/images/1803/image"),
            AtelierResultItem(id: 1804, title: "排练室午后窗光", width: 1024, height: 1536, url: "/api/atelier/images/1804/image"),
        ]
        atelierLife.openSpacePeekFromChat("atelier")
        capture("14-atelier-peek-sheet", root(atelierLife, model), settle: 1.0)

        // 8. T3 一级底栏纯原生工坊验收（暖纸浅色 / 暖黑深色 / 像聊天一样秒开新会话 / 原生会话详情 / 按文件高亮 Diff）
        let t3OverviewFixture = try Self.makeT3OverviewFixture()

        let t3LightLife = try fixtureLife(mode: .light)
        t3LightLife.t3Overview = t3OverviewFixture
        t3LightLife.selectedTab = .workshop
        capture("15-t3-workshop-light", root(t3LightLife, model))

        let t3DarkLife = try fixtureLife(mode: .dark)
        t3DarkLife.t3Overview = t3OverviewFixture
        t3DarkLife.selectedTab = .workshop
        capture("16-t3-workshop-dark", root(t3DarkLife, model))

        let t3ProjSegLife = try fixtureLife(mode: .light)
        t3ProjSegLife.t3Overview = t3OverviewFixture
        t3ProjSegLife.morePath = [.projects]
        capture("17-t3-projects-space", root(t3ProjSegLife, model))

        let t3ComposeLife = try fixtureLife(mode: .light)
        t3ComposeLife.t3Overview = t3OverviewFixture
        capture(
            "18-t3-quick-compose",
            T3QuickComposeView(initialProject: "箱庭", initialEnvironmentId: "env-mac")
                .environment(t3ComposeLife)
                .environment(\.hkPalette, t3ComposeLife.palette)
        )

        let t3DetailFixture = try LifeJSON.decode(T3ThreadDetailResponse.self, from: Data("""
        {
          "ok": true,
          "sampled_at": "2026-12-01T11:30:00Z",
          "meta": {
            "thread_id": "t-ios-1",
            "environment_id": "env-mac",
            "environment_label": "🐝",
            "project": "箱庭",
            "title": "把 T3 开发编程升格为底栏原生主功能",
            "status": "waiting",
            "settled": false,
            "pinned": true,
            "branch": "feat/ios-t3-tab-20261201",
            "provider": "antigravity_blue",
            "provider_label": "AGY·blue",
            "model": "gemini-4-neon",
            "model_options": {"thought_level": "high"},
            "runtime_mode": "full-access",
            "interaction_mode": "default",
            "updated_at": "2026-12-01T11:29:50Z"
          },
          "git": {
            "branch": "feat/ios-t3-tab-20261201",
            "files_changed": ["clients/ios/iOS/Views/Spaces/T3WorkshopTabView.swift", "hakoniwa/t3_rpc.py"],
            "total_additions": 342,
            "total_deletions": 48,
            "diff_files": [
              {
                "path": "clients/ios/iOS/Views/Spaces/T3WorkshopTabView.swift",
                "status": "added",
                "additions": 240,
                "deletions": 0,
                "patch": "@@ -0,0 +1,4 @@\\n+import SwiftUI\\n+struct T3WorkshopTabView: View {\\n+    var body: some View { EmptyView() }\\n+}"
              },
              {
                "path": "hakoniwa/t3_rpc.py",
                "status": "modified",
                "additions": 102,
                "deletions": 48,
                "patch": "@@ -620,2 +620,4 @@\\n-txt = clean_preview(raw_txt, limit=650)\\n+txt = clean_message_text(raw_txt, limit=24000)"
              }
            ]
          },
          "pending_requests": [
            {
              "request_id": "req-1",
              "kind": "user_input",
              "prompt": "确认底栏排法与主形态（共 2 题）",
              "questions": [
                {"id": "q1", "question": "底部菜单栏怎么排？", "options": ["聊天 / 今天 / 工坊 / 邮箱", "扩成 5 格"]},
                {"id": "q2", "question": "是否默认按项目分组？", "options": ["按项目分组", "按时间流"]}
              ]
            }
          ],
          "plans": [
            {
              "id": "plan-1",
              "kind": "proposed_plan",
              "status": "active",
              "title": "补齐按轮穿插、子代理与逐轮 Diff",
              "run_id": "run-2",
              "markdown": "1. 按 `run_id` 将思考与工具步骤穿插回每轮回复前\\n2. 详情页展示子代理进度与方案确认卡\\n3. 代码改动页支持按单轮切换 Diff"
            }
          ],
          "runs": [
            {"id": "run-1", "ordinal": 1, "status": "completed"},
            {"id": "run-2", "ordinal": 2, "status": "completed"}
          ],
          "subagents": [
            {
              "id": "sa-1",
              "thread_id": "t-child-1",
              "run_id": "run-2",
              "title": "协议核对子代理",
              "prompt": "查验 getTurnDiff 与 assets.createUrl 参数",
              "status": "completed"
            },
            {
              "id": "sa-2",
              "thread_id": "t-child-2",
              "run_id": "run-2",
              "title": "真机回归测试",
              "prompt": "执行 iOS 模拟器截图与单元测试",
              "status": "running"
            }
          ],
          "activities": [
            {"id": "a1", "run_id": "run-2", "ordinal": 1, "type": "reasoning", "status": "completed", "title": "思考过程", "summary": "梳理三机 T3 v2 协议字段与原生 SwiftUI 导航结构", "detail": "梳理三机 T3 v2 协议字段"},
            {"id": "a2", "run_id": "run-2", "ordinal": 2, "type": "command_execution", "status": "completed", "title": "执行 pytest", "summary": "36 passed", "detail": "$ pytest tests/test_t3_native.py\\n36 passed in 18.2s"}
          ],
          "queued_messages": [
            {"run_id": "rq-1", "text": "顺便帮我把真机包也装上", "created_at": "2026-12-01T11:29:55Z"}
          ],
          "messages": [
            {"id": "m-1", "run_id": "run-1", "ordinal": 0, "role": "user", "text": "箱庭的 iOS 客户端把开发编程放到下面菜单栏里，做成和原生 T3 iOS App 一样好用。", "created_at": "2026-12-01T11:25:00Z"},
            {"id": "m-2", "run_id": "run-2", "ordinal": 3, "role": "assistant", "text": "已补齐后端完整消息、工具步骤、按文件 Diff 与配置操控接口，iOS 端也已升格为底栏一级「工坊」。请确认以下两项：", "created_at": "2026-12-01T11:29:50Z"}
          ]
        }
        """.utf8))
        capture(
            "19-t3-thread-detail-native",
            NavigationStack {
                T3ThreadDetailView(
                    target: T3ThreadJumpTarget(threadId: "t-ios-1", environmentId: "env-mac", title: "把 T3 开发编程升格为底栏原生主功能"),
                    initialDetail: t3DetailFixture
                )
            }
            .environment(t3ComposeLife)
            .environment(\.hkPalette, t3ComposeLife.palette)
        )

        let liveDetailFixture = try LifeJSON.decode(T3ThreadDetailResponse.self, from: Data("""
        {
          "ok": true,
          "meta": {
            "thread_id": "t-live-1",
            "environment_id": "env-wsl",
            "environment_label": "nijika WSL",
            "project": "箱庭",
            "title": "自进化 · 箱庭邮件与工坊对齐",
            "status": "running",
            "is_dispatch": true,
            "model": "gemini-4-neon",
            "model_options": {"thought_level": "high"},
            "active_run_id": "run-live",
            "active_run_started_at": "2026-12-01T06:12:00Z",
            "updated_at": "2026-12-01T06:15:11Z"
          },
          "activities": [
            {"id": "la1", "run_id": "run-live", "ordinal": 1, "type": "command_execution", "status": "completed", "title": "执行 rg"},
            {"id": "la2", "run_id": "run-live", "ordinal": 2, "type": "file_change", "status": "completed", "title": "hakoniwa/mail.py"},
            {"id": "la3", "run_id": "run-live", "ordinal": 3, "type": "file_change", "status": "completed", "title": "hakoniwa/mail_http.py"},
            {"id": "la4", "run_id": "run-live", "ordinal": 5, "type": "command_execution", "status": "completed", "title": "执行 pytest"},
            {"id": "la5", "run_id": "run-live", "ordinal": 6, "type": "reasoning", "status": "completed", "title": "思考过程", "summary": "主工程已编译通过，正在核对邮件与工坊两处单测回归结果。"},
            {"id": "la6", "run_id": "run-live", "ordinal": 7, "type": "command_execution", "status": "running", "title": "执行 xcodebuild"}
          ],
          "messages": [
            {"id": "lm1", "run_id": "run-live", "ordinal": 0, "role": "user", "text": "你是「箱庭自进化」的单会话全流程执行代理，请先排查邮件与工坊同步接口并跑完回归测试。", "created_at": "2026-12-01T06:12:00Z"},
            {"id": "lm2", "run_id": "run-live", "ordinal": 4, "role": "assistant", "text": "代码已全部写完（按轮次穿插折叠摘要、相对路径清洗与防重绘优化）。现在开始跑全量单元测试。", "created_at": "2026-12-01T06:14:20Z"}
          ]
        }
        """.utf8))
        capture(
            "21-t3-thread-live-native",
            NavigationStack {
                T3ThreadDetailView(
                    target: T3ThreadJumpTarget(threadId: "t-live-1", environmentId: "env-wsl", title: "自进化 · 箱庭邮件与工坊对齐"),
                    initialDetail: liveDetailFixture
                )
            }
            .environment(t3ComposeLife)
            .environment(\.hkPalette, t3ComposeLife.palette)
        )

        if let gitFixture = t3DetailFixture.git {
            capture(
                "20-t3-diff-review",
                T3DiffReviewSheet(
                    title: t3DetailFixture.meta.title,
                    threadId: t3DetailFixture.meta.threadId,
                    environmentId: t3DetailFixture.meta.environmentId,
                    runs: t3DetailFixture.runs,
                    git: gitFixture
                )
                .environment(t3ComposeLife)
                .environment(\.hkPalette, t3ComposeLife.palette)
            )
        }

        // 深色暖黑模式全套工坊详情与 Diff 验收
        let t3DetailDarkLife = HakoniwaModel(appearanceMode: .dark)
        t3DetailDarkLife.owner = true
        t3DetailDarkLife.t3Overview = t3OverviewFixture
        capture(
            "22-t3-thread-live-dark",
            NavigationStack {
                T3ThreadDetailView(
                    target: T3ThreadJumpTarget(threadId: "t-live-1", environmentId: "env-wsl", title: "自进化 · 箱庭邮件与工坊对齐"),
                    initialDetail: liveDetailFixture
                )
            }
            .environment(t3DetailDarkLife)
            .environment(\.hkPalette, t3DetailDarkLife.palette)
            .preferredColorScheme(.dark)
        )

        if let gitFixture = t3DetailFixture.git {
            capture(
                "23-t3-diff-dark",
                T3DiffReviewSheet(
                    title: t3DetailFixture.meta.title,
                    threadId: t3DetailFixture.meta.threadId,
                    environmentId: t3DetailFixture.meta.environmentId,
                    runs: t3DetailFixture.runs,
                    git: gitFixture
                )
                .environment(t3DetailDarkLife)
                .environment(\.hkPalette, t3DetailDarkLife.palette)
                .preferredColorScheme(.dark)
            )
        }
    }
}
