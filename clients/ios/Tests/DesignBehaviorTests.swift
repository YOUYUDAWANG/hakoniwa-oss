import Observation
import SwiftUI
import Testing
import UIKit
import UserNotifications
import XCTest
@testable import Hibi

@Test func deskKitEditsOnlySendTheChangedItem() throws {
    let legacySnapshot = Data(#"{"sections":{"list":{"checked":{"a":true},"added":[{"id":"u_old","label":"旧项"}]},"plan":{"selected":"b"}},"updated_at":"2026-12-01T00:00:00Z"}"#.utf8)
    var state = try JSONDecoder().decode(DeskKitState.self, from: legacySnapshot)
    let patch = state.apply(DeskKitState(checked: ["a": false]), section: "list")
    let encoded = try JSONEncoder().encode(patch)
    let json = try JSONSerialization.jsonObject(with: encoded) as? [String: [String: [String: [String: Bool]]]]
    #expect(json == ["sections": ["list": ["checked": ["a": false]]]])
    #expect(state.sections?["list"]?.checked == ["a": false])
    #expect(state.sections?["list"]?.added?.map(\.id) == ["u_old"])
    #expect(state.sections?["plan"]?.selected == "b")
}

final class DesignBehaviorTests: XCTestCase {
    // MARK: - 她的回复按 Markdown 排版

    func testChatMarkdownRendersHeadingBulletsAndInlineStylesWithoutLosingText() {
        let rendered = ChatMarkdown.render("""
        ## 今天
        下午三点有**导师面谈**，地点在 63 号馆。
        - 一封煤炉的发货提醒
          * 立牌今晚截单
        """)
        let plain = String(rendered.characters)
        XCTAssertEqual(plain, "今天\n下午三点有导师面谈，地点在 63 号馆。\n• 一封煤炉的发货提醒\n  • 立牌今晚截单")

        let boldRuns = rendered.runs
            .filter { $0.inlinePresentationIntent?.contains(.stronglyEmphasized) == true }
            .map { String(rendered[$0.range].characters) }
        XCTAssertEqual(boldRuns, ["今天", "导师面谈"], "标题行和 ** ** 之间的字加粗，其余不加粗")
    }

    func testChatMarkdownKeepsPlainTextAndCodeBlocksVerbatim() {
        XCTAssertEqual(String(ChatMarkdown.render("好，14:30 提醒你。\n\n2 * 3 = 6").characters), "好，14:30 提醒你。\n\n2 * 3 = 6")
        let code = ChatMarkdown.render("跑这句：\n```\ngit status -- *.swift\n```\n就行")
        XCTAssertEqual(String(code.characters), "跑这句：\ngit status -- *.swift\n就行", "代码块里的星号不当成强调")
    }

    // MARK: - 壁纸怎么摆、字后面垫多浓

    func testWallpaperStripFollowsFocusAndStaysInsideImage() {
        let landscape = CGSize(width: 1536, height: 1024)
        let centered = WallpaperLook.visibleStrip(imageSize: landscape, focusX: 0.5)
        XCTAssertEqual(centered.width, (9.0 / 19.5) / 1.5, accuracy: 0.001, "横图在竖屏上只露约三成宽")
        XCTAssertEqual(centered.midX, 0.5, accuracy: 0.001)

        let right = WallpaperLook.visibleStrip(imageSize: landscape, focusX: 0.9)
        XCTAssertEqual(right.maxX, 1, accuracy: 0.001, "重心在右边时贴右边，不露出图外")
        let left = WallpaperLook.visibleStrip(imageSize: landscape, focusX: 0.02)
        XCTAssertEqual(left.minX, 0, accuracy: 0.001)

        let portrait = WallpaperLook.visibleStrip(imageSize: CGSize(width: 900, height: 2000), focusX: 0.9)
        XCTAssertEqual(portrait, CGRect(x: 0, y: 0, width: 1, height: 1), "竖图整张都露出来")
    }

    func testVeilIsOffOnDarkWallpapersAndStrongEnoughOnBrightOnes() {
        XCTAssertEqual(WallpaperLook(brightness: 0.2).veilStrength, 0, "暗壁纸不垫暗晕，原样露出来")

        // 垫完之后，白字（约 #FFFDF8）对最亮处的对比要过 4.5:1
        for brightness in [0.45, 0.7, 0.9, 1.0] {
            let veil = WallpaperLook(brightness: brightness).veilStrength
            let level = brightness * 255 * (1 - veil) + 18 * veil
            XCTAssertLessThanOrEqual(level, 96, "亮度 \(brightness) 的壁纸垫完仍然太亮")
            let background = Self.relativeLuminance(gray: level)
            XCTAssertGreaterThan((0.98 + 0.05) / (background + 0.05), 4.5)
        }
        XCTAssertLessThan(WallpaperLook(brightness: 0.45).veilStrength, WallpaperLook(brightness: 0.9).veilStrength)
    }

    private static func relativeLuminance(gray: Double) -> Double {
        let c = gray / 255
        return c <= 0.04045 ? c / 12.92 : pow((c + 0.055) / 1.055, 2.4)
    }

    // MARK: - 锁屏隐蔽底线与原生通知/灵动岛交互契约（ref / ref）

    @MainActor
    func testLockScreenCopyNeverLeaksRecordingOrMedicalWords() {
        var visible = [
            ActionableNotificationManager.decideTitle,
            ActionableNotificationManager.decideBody,
            ActionableNotificationManager.openActionTitle,
            ActionableNotificationManager.acceptActionTitle,
            ActionableNotificationManager.deferActionTitle,
            ActionableNotificationManager.rejectActionTitle,
            ActionableNotificationManager.watchGuardTitle,
            ActionableNotificationManager.resumeWatchTitle,
            ActionableNotificationManager.watchGuardReason(pausedByLowBattery: true),
            ActionableNotificationManager.watchGuardReason(pausedByLowBattery: false),
        ]
        visible.append(contentsOf: LiveSurfaceMode.allCases.compactMap(\.publicSubtitle))
        visible.append(contentsOf: LiveSurfaceMode.allCases.map(\.defaultTitle))
        let forbidden = ["录音", "采集", "麦克风", "续录", "药", "服药", "ADHD", "专注力", "逾期", "积压", "还有不少没传回来"]
        for text in visible {
            for word in forbidden {
                XCTAssertFalse(text.contains(word), "锁屏上会出现「\(text)」，里面不该有「\(word)」")
            }
        }
    }

    @MainActor
    func testInteractiveNotificationCategoriesAndFaceIDAuthContract() {
        let cats = ActionableNotificationManager.buildNotificationCategories()
        let byID = Dictionary(uniqueKeysWithValues: cats.map { ($0.identifier, $0) })
        XCTAssertEqual(Set(byID.keys), [
            ActionableNotificationManager.chatCategory,
            ActionableNotificationManager.decideCategory,
            ActionableNotificationManager.inquireCategory,
            ActionableNotificationManager.t3ApproveCategory,
            ActionableNotificationManager.t3ReplyCategory,
            ActionableNotificationManager.watchGuardCategory,
        ])

        // 虹夏对话与工坊回复必须具备原生文字输入框（UNTextInputNotificationAction）且带 Face ID 鉴权
        let chatReply = byID[ActionableNotificationManager.chatCategory]?.actions.first { $0.identifier == ActionableNotificationManager.chatReplyAction }
        XCTAssertTrue(chatReply is UNTextInputNotificationAction)
        XCTAssertTrue(chatReply?.options.contains(.authenticationRequired) == true)

        let t3Approve = byID[ActionableNotificationManager.t3ApproveCategory]?.actions.first { $0.identifier == ActionableNotificationManager.t3ApproveAction }
        XCTAssertTrue(t3Approve?.options.contains(.authenticationRequired) == true)
        XCTAssertFalse(t3Approve?.options.contains(.foreground) == true)

        let decideAccept = byID[ActionableNotificationManager.decideCategory]?.actions.first { $0.identifier == ActionableNotificationManager.acceptAction }
        XCTAssertTrue(decideAccept?.options.contains(.authenticationRequired) == true)
        XCTAssertFalse(decideAccept?.options.contains(.foreground) == true)
    }

    @MainActor
    func testAPNsEnvironmentDetectionFromProvisioningProfile() {
        let devPlist = Data("""
        CMS_PREFIX<?xml version="1.0" encoding="UTF-8"?>
        <plist version="1.0"><dict><key>Entitlements</key><dict><key>aps-environment</key><string>development</string></dict></dict></plist>CMS_SUFFIX
        """.utf8)
        let prodPlist = Data("""
        CMS_PREFIX<?xml version="1.0" encoding="UTF-8"?>
        <plist version="1.0"><dict><key>Entitlements</key><dict><key>aps-environment</key><string>production</string></dict></dict></plist>CMS_SUFFIX
        """.utf8)
        XCTAssertEqual(APNsPushBridge.detectAPNsEnvironment(mobileProvisionData: devPlist), "sandbox")
        XCTAssertEqual(APNsPushBridge.detectAPNsEnvironment(mobileProvisionData: prodPlist), "production")
    }

    @MainActor
    func testLiveActivityPriorityAndRichStateResolution() {
        let now = Date()
        let focusEnd = now.addingTimeInterval(1500)
        let t3Wait = T3LiveIslandSummary(
            waitingCount: 1, runningCount: 2, leadProject: "箱庭",
            leadTitle: "升级灵动岛", leadThreadID: "th-1", deepLink: "hakoniwa://t3?thread=th-1"
        )
        let t3Run = T3LiveIslandSummary(
            waitingCount: 0, runningCount: 2, leadProject: "箱庭",
            leadTitle: "跑测试", leadThreadID: "th-2", deepLink: "hakoniwa://t3?thread=th-2"
        )

        // T3 待拍板优先级高于专注倒计时
        let st1 = LiveActivityController.resolveContentState(
            watchRunning: false, needsAttention: false, herRunning: true,
            focusMode: .focus, focusTargetDate: focusEnd, focusTitle: "写报告",
            focusKind: "body_doubling", focusSessionID: "sess-1", t3Summary: t3Wait, now: now
        )
        XCTAssertEqual(st1?.mode, .workshop)
        XCTAssertEqual(st1?.needsAttention, true)
        XCTAssertEqual(st1?.title, "工坊待拍板 · 箱庭")

        // 专注倒计时优先级高于普通 T3 运行，并携带真实标题与 sessionID
        let st2 = LiveActivityController.resolveContentState(
            watchRunning: false, needsAttention: false, herRunning: true,
            focusMode: .focus, focusTargetDate: focusEnd, focusTitle: "写报告",
            focusKind: "body_doubling", focusSessionID: "sess-1", t3Summary: t3Run, now: now
        )
        XCTAssertEqual(st2?.mode, .focus)
        XCTAssertEqual(st2?.title, "写报告")
        XCTAssertEqual(st2?.activeSessionID, "sess-1")
        XCTAssertEqual(st2?.targetDate, focusEnd)

        // 无专注时展示 T3 运行中
        let st3 = LiveActivityController.resolveContentState(
            watchRunning: false, needsAttention: false, herRunning: false,
            focusMode: nil, focusTargetDate: nil, t3Summary: t3Run, now: now
        )
        XCTAssertEqual(st3?.mode, .workshop)
        XCTAssertEqual(st3?.isRunning, true)
        XCTAssertEqual(st3?.badgeCount, 2)

        // 全部空闲时返回 nil（自动收岛）
        let stIdle = LiveActivityController.resolveContentState(
            watchRunning: true, needsAttention: false, herRunning: false,
            focusMode: nil, focusTargetDate: nil, t3Summary: nil, now: now
        )
        XCTAssertNil(stIdle)
    }

    // MARK: - 系统表盘上的小组件

    func testWatchSnapshotReadsOldPayloadAndTracksAttentionAndSchedule() throws {
        // 升级前存下来的快照没有后加的两项，升级后照样读得出来
        let old = Data(#"{"isRecording":true,"sentToday":4,"pendingTransfers":1,"flagged":false,"updatedAt":0}"#.utf8)
        let decoded = try JSONDecoder().decode(WatchWidgetSnapshot.self, from: old)
        XCTAssertTrue(decoded.isRecording)
        XCTAssertFalse(decoded.needsAttention)
        XCTAssertNil(decoded.nextSchedule)

        // 要看一眼、下一个日程变了，都算内容变了，小组件要重画
        var attention = decoded
        attention.needsAttention = true
        XCTAssertFalse(decoded.hasSameContent(as: attention))
        var scheduled = decoded
        scheduled.nextSchedule = "15:00 组会"
        XCTAssertFalse(decoded.hasSameContent(as: scheduled))

        let roundTrip = try JSONDecoder().decode(WatchWidgetSnapshot.self, from: JSONEncoder().encode(scheduled))
        XCTAssertEqual(roundTrip, scheduled)
    }

    // MARK: - 聊天输入防乱滚回归测试（复现并锁死「打完字自动向上滚动」问题）

    @MainActor
    func testTypingAndFinishingDraftNeverScrollsChatStreamUpward() throws {
        guard let scene = UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene }).first else {
            throw XCTSkip("无可用 UIWindowScene")
        }

        let appModel = AppModel()
        let life = HakoniwaModel(appearanceMode: .light)
        life.owner = true
        let mainThread = ChatThreadSummary(id: 1, title: "虹夏", preview: "你好", unread: false, pin: "main")
        life.pinnedThreads = [mainThread]
        life.threads = [mainThread]
        life.currentThread = mainThread
        life.messages = (1...24).map { i in
            ChatMessage(
                id: i,
                role: i.isMultiple(of: 2) ? "user" : "assistant",
                parts: [ChatPart(type: "text", text: "第 \(i) 条对话消息，用来撑满整个屏幕以测试在底部输入、换行和选完词时列表偏移量是否稳定不向上乱滚。")],
                status: "done",
                createdAt: "2026-11-26T20:\(String(format: "%02d", i)):00+09:00"
            )
        }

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

        RunLoop.main.run(until: Date().addingTimeInterval(0.6))

        func findViews<T: UIView>(in root: UIView, as type: T.Type = T.self) -> [T] {
            var out: [T] = []
            if let match = root as? T { out.append(match) }
            for sub in root.subviews { out.append(contentsOf: findViews(in: sub, as: type)) }
            return out
        }

        let scrollViews: [UIScrollView] = findViews(in: window)
        guard let chatScroll = scrollViews.max(by: { $0.contentSize.height < $1.contentSize.height }),
              chatScroll.contentSize.height > chatScroll.bounds.height
        else {
            return XCTFail("应挂载出超过一屏高度的聊天主 ScrollView")
        }

        let baselineOffset = chatScroll.contentOffset.y
        XCTAssertGreaterThan(baselineOffset, 100, "首次打开应默认贴在最新消息底部")

        let textViews: [UITextView] = findViews(in: window)
        if let composerInput = textViews.first(where: { $0.isEditable }) {
            _ = composerInput.becomeFirstResponder()
            RunLoop.main.run(until: Date().addingTimeInterval(0.3))
            let afterFocusOffset = chatScroll.contentOffset.y
            XCTAssertGreaterThanOrEqual(afterFocusOffset, baselineOffset - 8, "聚焦弹出键盘不得把聊天列表向上拉回旧消息")

            composerInput.insertText("ni hao ")
            RunLoop.main.run(until: Date().addingTimeInterval(0.15))
            composerInput.text = "你好，帮我看一下明天下午三点组会的准备清单\n顺便记一下快递单号"
            composerInput.delegate?.textViewDidChange?(composerInput)
            RunLoop.main.run(until: Date().addingTimeInterval(0.25))

            XCTAssertGreaterThanOrEqual(
                chatScroll.contentOffset.y,
                afterFocusOffset - 8,
                "打字、换行与中文选词上屏完成后，屏幕绝不能自动向上回滚"
            )
        }
    }

    // MARK: - 5. 灵动岛专注倒计时跨前台同步不断链 + 带微秒 ISO 时间解析

    @MainActor
    func testLiveActivityPreservesActiveFocusCountdownAcrossForegroundSyncAndClearsOnEnd() {
        let now = Date(timeIntervalSince1970: 1_795_000_000)
        let target = now.addingTimeInterval(1500)

        let parsedFrac = ADHDSessionStore.parseISODate("2026-11-27T03:15:20.482910+09:00")
        let parsedPlain = ADHDSessionStore.parseISODate("2026-11-27T03:15:20+09:00")
        XCTAssertNotNil(parsedFrac, "必须兼容后端带微秒的 ISO8601 target_at")
        XCTAssertNotNil(parsedPlain)

        // 切回前台或虹夏刚回完消息（herRunning=false, watchRunning=false）时，正在进行的专注倒计时绝不能被误关
        let duringFocus = LiveActivityController.resolveContentState(
            watchRunning: false,
            needsAttention: false,
            herRunning: false,
            focusMode: .focus,
            focusTargetDate: target,
            now: now
        )
        XCTAssertEqual(duringFocus?.mode, .focus)
        XCTAssertEqual(duringFocus?.targetDate, target)
        XCTAssertEqual(duringFocus?.isRunning, true)

        // 手表提醒看一眼时，保留还未到期的倒计时目标时间
        let attentionDuringFocus = LiveActivityController.resolveContentState(
            watchRunning: true,
            needsAttention: true,
            herRunning: false,
            focusMode: .depart,
            focusTargetDate: target,
            now: now
        )
        XCTAssertEqual(attentionDuringFocus?.mode, .needsLook)
        XCTAssertEqual(attentionDuringFocus?.targetDate, target)

        // 倒计时已到期或专注结束，且无其他活动时自动收岛（返回 nil）
        let expired = LiveActivityController.resolveContentState(
            watchRunning: false,
            needsAttention: false,
            herRunning: false,
            focusMode: .focus,
            focusTargetDate: now.addingTimeInterval(-5),
            now: now
        )
        XCTAssertNil(expired)
    }

    // MARK: - 6. 地铁断网冷启动全空间本地快照恢复与退出清空

    @MainActor
    func testOfflineSubwaySnapshotCacheHydratesAllPrimarySpacesAndClearsOnLogout() async {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("hibi-subway-\(UUID().uuidString)")
        let cache = LocalSnapshotCache(directory: dir)
        defer { try? FileManager.default.removeItem(at: dir) }

        cache.save(Data(#"{"upcoming_schedule":[{"id":"s1","title":"早稻田组会","start_at":"2026-11-27T15:00:00+09:00","all_day":false}]}"#.utf8), for: "pulse")
        cache.save(Data(#"{"personal_finance":{"month_spent":36800,"currency":"JPY"}}"#.utf8), for: "observatory")
        cache.save(Data(#"{"filter":"useful","messages":[{"id":"m9","subject":"快递派送通知","from":"Yamato","unread":true}]}"#.utf8), for: "mailbox_default")
        let model = HakoniwaModel(snapshotCache: cache, appearanceMode: .system)
        let day = model.calendarSelectedDate
        let month = model.calendarMonth
        cache.save(Data(#"{"today":"\#(day)","month":"\#(month)","selected_date":"\#(day)","selected_detail":{"date":"\#(day)","events":[],"markers":[]}}"#.utf8), for: "calendar_current")
        cache.save(Data(#"[{"id":3,"slug":"yen-split","kind":"mini_tool","title":"代购分账器"}]"#.utf8), for: "sanctuary")

        model.hydrateFromCache(hasSession: true)

        XCTAssertEqual(model.nextSchedule?.title, "早稻田组会")
        XCTAssertEqual(model.observatory?.personalFinance?.monthSpent, 36800)
        XCTAssertEqual(model.mailbox?.messages.first?.subject, "快递派送通知")
        XCTAssertEqual(model.calendarSnapshot?.month, month)
        XCTAssertEqual(model.calendarSnapshot?.selectedDetail?.date, day)
        XCTAssertEqual(model.sanctuaryCreations.first?.slug, "yen-split")

        await model.logout()
        XCTAssertNil(cache.loadData(for: "observatory"))
        XCTAssertNil(cache.loadData(for: "mailbox_default"))
        XCTAssertNil(cache.loadData(for: "sanctuary"))
    }

    // MARK: - 7. 复盘转写原声切片坐标解析 + @Observable 按字段精准隔离验证

    @MainActor
    func testReviewTurnAudioCoordinatesAndObservableFieldIsolation() throws {
        let rawTurn = Data("""
        {"idx": 4, "chunk_id": "chk_20261127_01", "time_label": "15:12", "sentence_from": 9, "speaker_label": "及川教授", "text": "下周把实验对比补齐"}
        """.utf8)
        let turn = try LifeJSON.decode(ReviewSessionTurn.self, from: rawTurn)
        XCTAssertEqual(turn.time, "15:12")
        XCTAssertEqual(turn.chunkId, "chk_20261127_01")
        XCTAssertEqual(turn.sentenceFrom, 9)
        XCTAssertTrue(turn.canPlayAudio)

        let model = HakoniwaModel(appearanceMode: .light)
        model.messages = [ChatMessage(id: 1, role: "assistant", parts: [ChatPart(type: "text", text: "初始回复")], status: "done")]

        var chatInvalidated = false
        _ = withObservationTracking {
            model.messages.count
        } onChange: {
            chatInvalidated = true
        }

        // 后台静默更新未读数、邮箱筛选或空间加载态时，绝不能触发聊天消息列表重算
        model.unreadThreads = 5
        model.spaceLoading.insert(.mail)
        XCTAssertFalse(chatInvalidated, "@Observable 应精准隔离无关后台字段更新，不重算聊天视图")

        model.messages.append(ChatMessage(id: 2, role: "user", parts: [ChatPart(type: "text", text: "新消息")], status: "done"))
        XCTAssertTrue(chatInvalidated, "真实修改 messages 时必须立即触发观察回调")
    }

    // MARK: - 8. @Observable 流式 SSE 帧更新绝不触发 liveTurn 独占访问冲突崩溃

    @MainActor
    func testApplySSEFramesWithSeqNeverTriggersObservableExclusivityConflict() throws {
        let model = HakoniwaModel(appearanceMode: .dark)
        let main = ChatThreadSummary(id: 7, title: "虹夏", preview: "", unread: false, pin: "main")
        model.currentThread = main
        model.threads = [main]

        let rawSSE = """
        id: 1
        event: start
        data: {"thread":{"id":7,"title":"虹夏","pin":"main"},"assistant":{"id":88,"role":"assistant","parts":[],"status":"streaming"}}

        id: 2
        event: nijika
        data: {"message_id":88,"status":"在想…","thinking":"先查日程","said":"","beats":[],"text":"下午","steps":[],"steers":[]}

        id: 3
        event: nijika
        data: {"message_id":88,"status":"在说…","thinking":"先查日程","said":"","beats":[],"text":"下午三点有组会","steps":[],"steers":[]}

        id: 4
        event: title
        data: {"thread_id":7,"title":"周四组会确认"}

        id: 5
        event: done
        data: {"message":{"id":88,"thread_id":7,"role":"assistant","parts":[{"type":"text","text":"下午三点有组会"}],"status":"done"}}

        """

        let frames = try ChatSSEDecoder.parseAll(rawSSE)
        XCTAssertEqual(frames.count, 5)

        var observedTurnChanges = 0
        for frame in frames {
            _ = withObservationTracking {
                model.liveTurn?.text
            } onChange: {
                observedTurnChanges += 1
            }
            _ = model.applyFrame(frame)
        }

        XCTAssertGreaterThan(observedTurnChanges, 0)
        XCTAssertNil(model.liveTurn, "done 帧后 liveTurn 应干净归零")
        XCTAssertEqual(model.currentThread?.title, "周四组会确认")
        XCTAssertEqual(model.messages.last?.plainText, "下午三点有组会")
    }

    // MARK: - 9. 对话图片/音频/视频 Markdown 与附件块全品类解析验证

    @MainActor
    func testChatMarkdownAndMessagePartsExtractImageAudioVideoAndSafeExternalMedia() {
        let md = """
        画好啦，给你看：
        ![水彩草图](/api/nijika/drawings/42/image)
        喏，这回把手机架远了点：
        https://hakoniwa.example.com/api/nijika/drawings/36/image
        ![画桌改图](https://hakoniwa.example.com/api/atelier/images/1803/image)
        顺便把刚才那段录音和演示录屏也发给你：
        [语音回复.mp3](/api/chat/files/tok_audio_1)
        [操作演示.mp4](/api/chat/files/tok_video_2)
        [无后缀附件](/api/chat/files/tok_auto_3)
        ![外链参考图](https://example.com/ref.png)
        伪造域名不能当成站内图：https://evil.example.com/api/nijika/drawings/99/image
        """

        let blocks = ChatMarkdown.parseBlocks(md)
        let mediaBlocks = blocks.compactMap { block -> (ChatInlineMediaKind, String, String)? in
            if case let .media(_, kind, target, label) = block {
                return (kind, target, label)
            }
            return nil
        }

        XCTAssertEqual(mediaBlocks.count, 7)
        XCTAssertEqual(mediaBlocks[0].0, .image)
        XCTAssertEqual(mediaBlocks[0].1, "/api/nijika/drawings/42/image")
        XCTAssertEqual(mediaBlocks[1].0, .image)
        XCTAssertEqual(mediaBlocks[1].1, "/api/nijika/drawings/36/image")
        XCTAssertEqual(mediaBlocks[2].0, .image)
        XCTAssertEqual(mediaBlocks[2].1, "/api/atelier/images/1803/image")
        XCTAssertEqual(mediaBlocks[3].0, .audio)
        XCTAssertEqual(mediaBlocks[3].1, "/api/chat/files/tok_audio_1")
        XCTAssertEqual(mediaBlocks[4].0, .video)
        XCTAssertEqual(mediaBlocks[4].1, "/api/chat/files/tok_video_2")
        XCTAssertEqual(mediaBlocks[5].0, .file)
        XCTAssertEqual(mediaBlocks[5].1, "/api/chat/files/tok_auto_3")
        XCTAssertEqual(mediaBlocks[6].0, .externalImage, "第三方外链图必须走安全外链胶囊，不静默自动拉取")

        let msg = ChatMessage(
            id: 200,
            role: "user",
            parts: [
                ChatPart(type: "image", fileId: "f_img", name: "photo.jpg"),
                ChatPart(type: "file", fileId: "f_aud", name: "memo.m4a", mime: "audio/mp4"),
                ChatPart(type: "file", fileId: "f_vid", name: "clip.mov", mime: "video/quicktime"),
                ChatPart(type: "file", fileId: "f_pdf", name: "paper.pdf", mime: "application/pdf"),
            ],
            status: "done"
        )
        XCTAssertEqual(msg.mediaAttachments.map(\.kind), [.image, .audio, .video, .document])

        let model = HakoniwaModel(appearanceMode: .light)
        XCTAssertEqual(model.normalizeOwnAPIPath("/api/chat/files/abc_123"), "api/chat/files/abc_123")
        XCTAssertEqual(model.normalizeOwnAPIPath("https://hakoniwa.example.com/api/nijika/drawings/36/image"), "api/nijika/drawings/36/image")
        XCTAssertEqual(model.normalizeOwnAPIPath("https://hakoniwa.example.com/api/atelier/images/1803/image"), "api/atelier/images/1803/image")
        XCTAssertNil(model.normalizeOwnAPIPath("/api/chat/files/../secrets"), "必须拦截含 .. 的路径穿越")
        XCTAssertNil(model.normalizeOwnAPIPath("https://evil.example.com/api/chat/files/abc_123"))
    }

    // MARK: - 10. 系统通知点击回调整体必须在主线程触发 UIKit completionHandler（防 UIApplication 快照断言闪退）

    func testNotificationResponseAlwaysInvokesCompletionOnMainThread() async {
        let exp = expectation(description: "completion on main thread")
        var callbackOnMain = false
        var openedDecisionID: String?

        await MainActor.run {
            ActionableNotificationManager.shared.onOpenDecision = { id in
                openedDecisionID = id
            }
        }

        Task.detached {
            ActionableNotificationManager.shared.handleNotificationResponse(
                actionID: ActionableNotificationManager.openAction,
                decisionID: "dec-42"
            ) {
                callbackOnMain = Thread.isMainThread
                exp.fulfill()
            }
        }

        await fulfillment(of: [exp], timeout: 2.0)
        XCTAssertTrue(callbackOnMain, "UNUserNotificationCenter completionHandler 必须在主线程执行，否则 UIKit 快照更新会崩溃")
        let capturedID = await MainActor.run { openedDecisionID }
        XCTAssertEqual(capturedID, "dec-42")
    }

    // MARK: - 11. 远端曲绘灵动岛真源对账（防止 410 过期/丢包僵尸转圈，同时绝不误收仍在跑的任务或本地专注）

    @MainActor
    func testRemoteAtelierLiveActivityReconciliationDecodesAndResolvesAllStates() throws {
        let now = Date(timeIntervalSince1970: 1_796_177_500)

        // 1. 服务端确认已无活跃任务，且最后结束已是数小时前（复现 12-02 00:25 -> 11:17 僵尸曲绘岛）-> 立即收岛
        let staleEndJSON = Data("""
        {"active":false,"winner":null,"last_end":{"title":"曲绘已完成","subtitle":"曲绘 · なにが悪い","ts":1796138742.0},"sampled_at":"2026-12-02T02:17:00+00:00"}
        """.utf8)
        let staleState = try JSONDecoder().decode(ServerLiveActivityState.self, from: staleEndJSON)
        XCTAssertFalse(staleState.active)
        let staleAction = LiveActivityController.decideRemoteActivityAction(
            currentSessionKind: "atelier",
            currentActiveSessionID: "atelier-2953",
            localState: nil,
            serverState: staleState,
            now: now
        )
        XCTAssertEqual(staleAction, .end(title: nil, subtitle: nil, dismissImmediately: true))

        // 2. 服务端刚刚结束（成功或失败，120s 内）-> 展示终态文案（停止转圈）并随后收岛
        let recentFailJSON = Data("""
        {"active":false,"winner":null,"last_end":{"title":"曲绘未画成","subtitle":"曲绘 · 失败测试","ts":1796177480.0},"sampled_at":"2026-12-02T02:17:00+00:00"}
        """.utf8)
        let recentFailState = try JSONDecoder().decode(ServerLiveActivityState.self, from: recentFailJSON)
        let failAction = LiveActivityController.decideRemoteActivityAction(
            currentSessionKind: "atelier",
            currentActiveSessionID: "atelier-3001",
            localState: nil,
            serverState: recentFailState,
            now: now
        )
        XCTAssertEqual(failAction, .end(title: "曲绘未画成", subtitle: "曲绘 · 失败测试", dismissImmediately: false))

        // 3. 服务端确认仍有曲绘在跑（含新任务替代旧任务）-> 绝不误收，且刷新最新进度与 sessionID
        let activeAtelierJSON = Data("""
        {"active":true,"winner":{"source":"atelier","mode":"generating","title":"曲绘生成中","subtitle":"曲绘 · 新曲 · 1/2","is_running":true,"needs_attention":false,"target_ts":null,"session_kind":"atelier","active_session_id":"atelier-3002","deep_link":"hakoniwa://atelier","progress":0.5,"badge_count":null},"last_end":null,"sampled_at":"2026-12-02T02:17:00+00:00"}
        """.utf8)
        let activeState = try JSONDecoder().decode(ServerLiveActivityState.self, from: activeAtelierJSON)
        let runningAction = LiveActivityController.decideRemoteActivityAction(
            currentSessionKind: "atelier",
            currentActiveSessionID: "atelier-3001",
            localState: nil,
            serverState: activeState,
            now: now
        )
        XCTAssertEqual(
            runningAction,
            .update(
                title: "曲绘生成中",
                subtitle: "曲绘 · 新曲 · 1/2",
                mode: .generating,
                isRunning: true,
                progress: 0.5,
                sessionKind: "atelier",
                activeSessionID: "atelier-3002",
                deepLink: "hakoniwa://atelier"
            )
        )

        // 4. 若本地有更高优先级的专注倒计时（85 > atelier 70），即使服务端返回 atelier 活跃或无远端通道，绝不覆写也绝不误杀本地专注岛
        let localFocus = HakoniwaCaptureAttributes.ContentState(
            mode: .focus, isRunning: true, targetDate: now.addingTimeInterval(900),
            needsAttention: false, title: "写论文", sessionKind: "focus", activeSessionID: "focus-1"
        )
        XCTAssertEqual(
            LiveActivityController.decideRemoteActivityAction(
                currentSessionKind: "focus",
                currentActiveSessionID: "focus-1",
                localState: localFocus,
                serverState: staleState,
                now: now
            ),
            .keep
        )
        XCTAssertEqual(
            LiveActivityController.decideRemoteActivityAction(
                currentSessionKind: "focus",
                currentActiveSessionID: "focus-1",
                localState: localFocus,
                serverState: activeState,
                now: now
            ),
            .keep
        )

        // 5. 未知 mode 不得误回退为 .generating；残留 nijika 僵尸岛在服务端切到 t3 时自动刷新
        let unknownModeJSON = Data("""
        {"active":true,"winner":{"source":"other","mode":"mystery_future_mode","title":"未知","subtitle":"","is_running":true,"needs_attention":false,"target_ts":null,"session_kind":"other","active_session_id":"o-1","deep_link":"","progress":null,"badge_count":null},"last_end":null,"sampled_at":"2026-12-02T02:17:00+00:00"}
        """.utf8)
        let unknownState = try JSONDecoder().decode(ServerLiveActivityState.self, from: unknownModeJSON)
        XCTAssertEqual(
            LiveActivityController.decideRemoteActivityAction(
                currentSessionKind: "atelier", currentActiveSessionID: "atelier-1",
                localState: nil, serverState: unknownState, now: now
            ),
            .end(title: nil, subtitle: nil, dismissImmediately: true)
        )
    }
}
