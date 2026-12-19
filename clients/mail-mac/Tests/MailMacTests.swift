import AppKit
import Foundation
import XCTest

final class MailMacTests: XCTestCase {
    // MARK: - 1. Model Contract Decoding

    func testDecodeThreadsResponseAndDerivedFields() throws {
        let json = """
        {
          "account": "all",
          "kind": "aggregate",
          "view": "aggregate",
          "tab": "todo",
          "primary": "main@example.com",
          "can_send": true,
          "needs_reauth": false,
          "accounts": [
            {
              "email": "main@example.com",
              "kind": "gmail",
              "label": "Gmail",
              "display_label": "主箱",
              "badge_label": "主箱",
              "color_tag": "amber",
              "can_send": true,
              "can_modify": true,
              "needs_reauth": false,
              "primary": true,
              "unread_count": 3
            }
          ],
          "counts": {
            "todo": 2,
            "unread": 5,
            "waiting": 1,
            "snoozed": 0,
            "bundle": 12,
            "bundle_platforms": 4,
            "finance": 3,
            "school": 1,
            "archived_noise": 44,
            "all": 100,
            "pending_outbox": 1,
            "shield_rules": 7
          },
          "threads": [
            {
              "thread_key": "th-101",
              "id": "msg-101",
              "latest_msg_id": "msg-101",
              "account": "main@example.com",
              "account_label": "主箱",
              "account_color": "amber",
              "can_reply": true,
              "can_modify": true,
              "from": "佐藤 <sato@example.com>",
              "from_name": "佐藤",
              "from_addr": "sato@example.com",
              "sender_domain": "example.com",
              "platform_name": "早稻田大学",
              "subject": "ゼミ発表確認",
              "snippet": "确认下周发表",
              "summary": "下周三发表安排",
              "action": "周五前回复题目",
              "kind": "school",
              "date": "2026-12-16T01:00:00Z",
              "box": "inbox",
              "lane": "focus",
              "message_count": 3,
              "unread_count": 1,
              "unread": true,
              "has_attachments": true,
              "has_action": true,
              "is_important": true,
              "direct": true,
              "finance_links": {
                "transactions": [{"amount": 4200, "currency": "JPY", "voided": false}],
                "subscriptions": []
              }
            }
          ],
          "clusters": [],
          "per_account_unread": {"main@example.com": 3},
          "offset": 0,
          "limit": 60,
          "has_more": false,
          "unread_known": true
        }
        """
        let decoded = try JSONDecoder().decode(MailThreadsResponse.self, from: Data(json.utf8))
        XCTAssertEqual(decoded.accounts.count, 1)
        XCTAssertEqual(decoded.accounts[0].shortName, "主箱")
        XCTAssertEqual(decoded.counts.todo, 2)
        XCTAssertEqual(decoded.counts.bundlePlatforms, 4)
        XCTAssertEqual(decoded.threads.count, 1)
        let t = decoded.threads[0]
        XCTAssertTrue(t.isUnread)
        XCTAssertTrue(t.displaySnippet.contains("已记账 ¥4,200"))
        XCTAssertTrue(t.displaySnippet.contains("周五前回复题目"))
        XCTAssertTrue(t.displaySnippet.contains("下周三发表安排"))
    }

    func testDecodeThreadDetailWithPhishingAndICS() throws {
        let json = """
        {
          "thread": {
            "thread_key": "th-202",
            "account": "main@example.com",
            "account_label": "主箱",
            "account_color": "sky",
            "subject": "项目评审邀请",
            "summary": "周五上午评审",
            "action": "确认是否参加",
            "action_msg_id": "msg-202",
            "latest_msg_id": "msg-202",
            "box": "inbox",
            "lane": "focus",
            "can_reply": true,
            "can_modify": true
          },
          "sender_profile": {
            "domain": "example.co.jp",
            "sender_email": "alice@example.co.jp",
            "sender_name": "Alice",
            "platform_name": "Example",
            "inbox_thread_count": 4,
            "inbox_message_count": 6,
            "recommended_route": "focus"
          },
          "messages": [
            {
              "id": "msg-202",
              "direction": "inbound",
              "account": "main@example.com",
              "from": "Alice <alice@example.co.jp>",
              "from_name": "Alice",
              "from_addr": "alice@example.co.jp",
              "to": "main@example.com",
              "subject": "项目评审邀请",
              "date": "2026-12-16T02:00:00Z",
              "body": "请准时参会",
              "html": "<p>请准时参会</p>",
              "has_remote_images": true,
              "images_loaded": false,
              "security": {
                "level": "warning",
                "title": "发件身份校验提醒",
                "detail": "Reply-To 指向外部域名",
                "spf": "pass",
                "dkim": "fail",
                "dmarc": "none"
              },
              "ics_invite": {
                "uid": "ics-uid-1",
                "title": "项目评审",
                "start_at": "2026-12-18T01:00:00Z",
                "end_at": "2026-12-18T02:00:00Z",
                "all_day": false,
                "location": "Zoom",
                "organizer_email": "alice@example.co.jp",
                "meeting_link": "https://zoom.us/j/123",
                "conflicts": [{"id": "c1", "summary": "早会", "start_at": "2026-12-18T01:00:00Z", "end_at": "2026-12-18T01:30:00Z"}],
                "conflict_status": "conflict"
              }
            }
          ]
        }
        """
        let detail = try JSONDecoder().decode(MailThreadDetail.self, from: Data(json.utf8))
        XCTAssertEqual(detail.thread.actionMsgID, "msg-202")
        XCTAssertEqual(detail.senderProfile?.displayName, "Example")
        XCTAssertEqual(detail.messages.count, 1)
        XCTAssertEqual(detail.messages[0].security?.level, "warning")
        XCTAssertEqual(detail.messages[0].icsInvite?.conflicts.count, 1)
    }

    // MARK: - 2. Auth Flows & Same-Origin Cookie Isolation

    func testOIDCCallbackParserValidAndInvalid() throws {
        let loginURL = try XCTUnwrap(MailOIDCCallbackParser.loginURL(baseURL: URL(string: "https://hakoniwa.example.com")!))
        XCTAssertEqual(loginURL.absoluteString, "https://hakoniwa.example.com/api/auth/oidc/login?native_scheme=hkmail")

        let okCode = try MailOIDCCallbackParser.parseCallbackURL(URL(string: "hkmail://auth/oidc?code=handoff_xyz")!)
        XCTAssertEqual(okCode, "handoff_xyz")

        XCTAssertThrowsError(try MailOIDCCallbackParser.parseCallbackURL(URL(string: "hkmail://auth/oidc?oidc_error=denied")!))
        XCTAssertThrowsError(try MailOIDCCallbackParser.parseCallbackURL(URL(string: "hkgallery://auth/oidc?code=abc")!))
    }

    func testRestoreSessionAndSameOriginCookieIsolation() async throws {
        let session = makeMockSession { req in
            let url = try XCTUnwrap(req.url)
            let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
            return (resp, Data("{\"logged_in\":true,\"device\":\"MacBook Air\",\"oidc_enabled\":true}".utf8))
        }
        let memStore = InMemorySessionStore()
        try memStore.saveSession(MailStoredSession(token: "secret_tok", method: .oidc, deviceName: "MacBook", serverURL: "https://mail.test.local"))
        let auth = MailAuthManager(baseURL: URL(string: "https://mail.test.local")!, store: memStore, urlSession: session)

        let st = await auth.restoreSession()
        XCTAssertEqual(st, .authenticated(method: .oidc, offline: false))
        XCTAssertEqual(
            auth.cookieHeader(for: URL(string: "https://mail.test.local/api/mailbox/threads")!),
            "hk_oidc_session=secret_tok"
        )
        // 第三方域名或降级 HTTP 绝不泄露 Cookie
        XCTAssertNil(auth.cookieHeader(for: URL(string: "https://evil.example.com/api/mailbox/threads")!))
        XCTAssertNil(auth.cookieHeader(for: URL(string: "http://mail.test.local/api/mailbox/threads")!))
    }

    func testRestoreSessionClearsWhenServerRevokedAndKeepsOfflineOnNetworkFailure() async throws {
        // 1) 服务端明确 logged_in=false：清除本地会话
        let revokedSession = makeMockSession { req in
            let resp = HTTPURLResponse(url: req.url!, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
            return (resp, Data("{\"logged_in\":false}".utf8))
        }
        let store1 = InMemorySessionStore()
        try store1.saveSession(MailStoredSession(token: "old_tok", method: .passkey, serverURL: "https://mail.test.local"))
        let auth1 = MailAuthManager(baseURL: URL(string: "https://mail.test.local")!, store: store1, urlSession: revokedSession)
        let st1 = await auth1.restoreSession()
        XCTAssertEqual(st1, .unauthenticated)
        XCTAssertNil(store1.loadSession())

        // 2) 网络不可达：降级为离线可用状态，保留会话以便读本地缓存
        let offlineSession = makeMockSession { _ in
            throw URLError(.notConnectedToInternet)
        }
        let store2 = InMemorySessionStore()
        try store2.saveSession(MailStoredSession(token: "good_tok", method: .passkey, serverURL: "https://mail.test.local"))
        let auth2 = MailAuthManager(baseURL: URL(string: "https://mail.test.local")!, store: store2, urlSession: offlineSession)
        let st2 = await auth2.restoreSession()
        XCTAssertEqual(st2, .authenticated(method: .passkey, offline: true))
        XCTAssertNotNil(store2.loadSession())
    }

    func testOIDCSignInExchangesCodeAndPersistsCookie() async throws {
        let mockURLSession = makeMockSession { req in
            let path = req.url?.path ?? ""
            if path == "/api/auth/state" {
                let loggedIn = (req.value(forHTTPHeaderField: "Cookie") ?? "").contains("hk_oidc_session=oidc_live_999")
                let resp = HTTPURLResponse(url: req.url!, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
                return (resp, Data("{\"logged_in\":\(loggedIn ? "true" : "false"),\"oidc_enabled\":true,\"device\":\"MacBook\"}".utf8))
            }
            if path == "/api/auth/oidc/native-exchange" {
                let resp = HTTPURLResponse(
                    url: req.url!,
                    statusCode: 200,
                    httpVersion: nil,
                    headerFields: [
                        "Content-Type": "application/json",
                        "Set-Cookie": "hk_oidc_session=oidc_live_999; Path=/; HttpOnly; Secure",
                    ]
                )!
                return (resp, Data("{\"ok\":true,\"cookie_name\":\"hk_oidc_session\"}".utf8))
            }
            XCTFail("Unexpected path: \(path)")
            throw URLError(.badURL)
        }
        let store = InMemorySessionStore()
        let oidcMock = MockOIDCAuthorizer(callbackURL: URL(string: "hkmail://auth/oidc?code=one_time_code")!)
        let auth = MailAuthManager(
            baseURL: URL(string: "https://mail.test.local")!,
            store: store,
            urlSession: mockURLSession,
            oidcAuthorizer: oidcMock
        )
        try await auth.signInWithOIDC()
        XCTAssertEqual(auth.status, .authenticated(method: .oidc, offline: false))
        XCTAssertEqual(store.loadSession()?.token, "oidc_live_999")
        XCTAssertEqual(store.loadSession()?.method, .oidc)
    }

    // MARK: - 3. External Link Anti-Phishing Policy

    func testExternalLinkPolicyRespectsMultiPartTLDAndTrust() {
        let trusted: Set<String> = ["trusted.org"]
        XCTAssertFalse(MailExternalLinkPolicy.needsConfirmation(
            url: URL(string: "https://mail.waseda.ac.jp/login")!,
            senderDomain: "notify.waseda.ac.jp",
            trustedHosts: trusted
        ))
        XCTAssertTrue(MailExternalLinkPolicy.needsConfirmation(
            url: URL(string: "https://phish.co.jp/login")!,
            senderDomain: "amazon.co.jp",
            trustedHosts: trusted
        ))
        XCTAssertFalse(MailExternalLinkPolicy.needsConfirmation(
            url: URL(string: "https://trusted.org/doc")!,
            senderDomain: "other.com",
            trustedHosts: trusted
        ))
    }

    // MARK: - 4. Compose Helpers & Mailto Parsing

    func testComposeReplyAllDeduplicatesSelfAndTo() throws {
        let msgJSON = """
        {
          "id": "m1",
          "direction": "inbound",
          "account": "me@example.com",
          "from": "Alice <alice@example.com>",
          "from_name": "Alice",
          "from_addr": "alice@example.com",
          "to": "Me <me@example.com>, Bob <bob@example.com>",
          "cc": "Carol <carol@example.com>, alice@example.com, bob@example.com",
          "subject": "Re: 周报",
          "date": "2026-12-16T01:00:00Z",
          "body": "hello"
        }
        """
        let msg = try JSONDecoder().decode(MailMessage.self, from: Data(msgJSON.utf8))
        let seed = MailComposeDraftSeed.reply(to: msg, all: true, selfAccount: "me@example.com")
        XCTAssertEqual(seed.subject, "Re: 周报")
        XCTAssertEqual(seed.to, "alice@example.com")
        XCTAssertEqual(seed.cc, "Bob <bob@example.com>, Carol <carol@example.com>")

        let mailto = try XCTUnwrap(MailComposeHelper.parseMailtoURL(URL(string: "mailto:hi@example.com?subject=Hello&cc=a@example.com")!))
        XCTAssertEqual(mailto.to, "hi@example.com")
        XCTAssertEqual(mailto.subject, "Hello")
        XCTAssertEqual(mailto.cc, "a@example.com")
    }

    // MARK: - 5. Offline Cache Round-Trip & Clear

    func testOfflineCacheRoundTripAndClear() async throws {
        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent("hkmail-cache-test-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: tmpDir) }

        let cache = MailOfflineCache(rootURL: tmpDir)
        let outbox = MailOutboxResponse(pending: [], drafts: [], queued: [], recent: [])
        await cache.saveOutbox(outbox)
        let loadedOutbox = await cache.loadOutbox()
        XCTAssertNotNil(loadedOutbox)

        let detailJSON = """
        {
          "thread": {"thread_key": "tk-9", "account": "me@example.com", "subject": "缓存测试"},
          "messages": []
        }
        """
        let detail = try JSONDecoder().decode(MailThreadDetail.self, from: Data(detailJSON.utf8))
        await cache.saveDetail(detail)
        let loadedDetail = await cache.loadDetail(account: "me@example.com", threadKey: "tk-9")
        XCTAssertEqual(loadedDetail?.thread.subject, "缓存测试")

        await cache.clearAll()
        let afterClear = await cache.loadDetail(account: "me@example.com", threadKey: "tk-9")
        XCTAssertNil(afterClear)
    }

    // MARK: - 6. Same-Origin Image Proxy Guard

    func testProxyResourceRejectsDisallowedPaths() async {
        let auth = MailAuthManager(baseURL: URL(string: "https://mail.test.local")!, store: InMemorySessionStore())
        let api = MailAPIClient(auth: auth)
        do {
            _ = try await api.fetchSameOriginResource(relativePathAndQuery: "/api/inventory")
            XCTFail("Expected forbidden error for non-mail proxy path")
        } catch let err as MailClientError {
            XCTAssertEqual(err.status, 403)
        } catch {
            XCTFail("Unexpected error: \(error)")
        }
    }

    // MARK: - 7. SSE Incremental Parser (Preserves Empty Line Frame Boundaries)

    func testSSEParserDispatchesFramesAcrossLFAndCRLFAndTracksLastEventID() {
        var parser = MailSSEParser()
        let raw = Data("""
        : keep-alive\n\n\
        id: ab12cd34:7\n\
        event: resource_changed\n\
        data: {"collection":"mail"}\n\n\
        id: ab12cd34:8\r\n\
        event: resync\r\n\
        data: {"reason":"gap"}\r\n\r\n
        """.utf8)
        let frames = parser.feed(raw)
        XCTAssertEqual(frames.count, 2)
        XCTAssertEqual(frames[0], MailSSEFrame(id: "ab12cd34:7", event: "resource_changed", data: "{\"collection\":\"mail\"}"))
        XCTAssertEqual(frames[1], MailSSEFrame(id: "ab12cd34:8", event: "resync", data: "{\"reason\":\"gap\"}"))
        XCTAssertEqual(parser.lastEventID, "ab12cd34:8")
    }

    // MARK: - 8. Undo Action Reverse Mapping & Select All

    func testUndoRecordReverseActionCoversCoreMailActions() {
        XCTAssertEqual(MailUndoRecord.reverseAction(for: "archive")?.undoAction, "unarchive")
        XCTAssertEqual(MailUndoRecord.reverseAction(for: "trash")?.undoAction, "untrash")
        XCTAssertEqual(MailUndoRecord.reverseAction(for: "read")?.undoAction, "unread")
        XCTAssertEqual(MailUndoRecord.reverseAction(for: "unread")?.undoAction, "read")
        XCTAssertEqual(MailUndoRecord.reverseAction(for: "snooze")?.undoAction, "unsnooze")
        XCTAssertNil(MailUndoRecord.reverseAction(for: "unknown_op"))
    }

    @MainActor
    func testSelectAllAndDeselectAllThreads() throws {
        let json = """
        [
          {"thread_key": "t1", "id": "m1", "account": "a@example.com", "subject": "One"},
          {"thread_key": "t2", "id": "m2", "account": "a@example.com", "subject": "Two"}
        ]
        """
        let list = try JSONDecoder().decode([MailThreadSummary].self, from: Data(json.utf8))
        let store = MailStore(auth: MailAuthManager(baseURL: URL(string: "https://mail.test.local")!, store: InMemorySessionStore()))
        store.selectedTab = .todo
        store.threads = list
        store.selectAllThreads()
        XCTAssertEqual(store.multiSelectedIDs, Set(["a@example.com::t1", "a@example.com::t2"]))
        store.deselectAllThreads()
        XCTAssertTrue(store.multiSelectedIDs.isEmpty)
    }

    // MARK: - 9. Regression Tests for P0/P1/P2 Fixes

    func testLocalDraftStorageRoundTripAndCacheClearPreservation() async throws {
        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent("hkmail-draft-test-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: tmpDir) }

        let cache = MailOfflineCache(rootURL: tmpDir)
        let draft = MailLocalDraft(
            draftKey: "draft-abc",
            mode: "edit_pending",
            outboxID: 77,
            account: "me@example.com",
            to: "alice@example.com",
            cc: "",
            bcc: "",
            subject: "断网测试",
            body: "重要正文绝不能丢",
            replyToMsgID: "msg-1",
            attachments: [],
            updatedAt: Date(),
            syncState: "local_only",
            lastError: nil
        )
        XCTAssertTrue(cache.draftStorage.saveSync(draft))
        let listed = cache.draftStorage.listSync()
        XCTAssertEqual(listed.count, 1)
        XCTAssertEqual(listed[0].body, "重要正文绝不能丢")

        // 默认清空离线缓存应保留未同步的本地草稿
        await cache.clearAll(includeLocalDrafts: false)
        XCTAssertEqual(cache.draftStorage.listSync().count, 1)

        // 退出登录时（includeLocalDrafts: true）才彻底清除
        await cache.clearAll(includeLocalDrafts: true)
        XCTAssertTrue(cache.draftStorage.listSync().isEmpty)
    }

    func testComposeGuardrailsEmailValidationMissingAttachmentAndMailtoQueryTo() throws {
        // 1) 邮箱格式校验
        XCTAssertTrue(MailComposeHelper.isValidEmail("Alice <alice@example.co.jp>"))
        XCTAssertTrue(MailComposeHelper.isValidEmail("bob+tag@example.com"))
        XCTAssertFalse(MailComposeHelper.isValidEmail("not-an-email"))
        XCTAssertFalse(MailComposeHelper.isValidEmail("bad@localhost"))
        XCTAssertEqual(
            MailComposeHelper.invalidAddresses(in: ["ok@example.com", "oops@", "bad domain@example.com"]),
            ["oops@", "bad domain@example.com"]
        )

        // 2) 附件遗漏提醒：正文提到附件触发，但仅引用原文里提到不误报
        XCTAssertTrue(MailComposeHelper.mentionsMissingAttachment(subject: "周报", body: "详见附件，请查收", attachmentCount: 0))
        XCTAssertFalse(MailComposeHelper.mentionsMissingAttachment(subject: "周报", body: "详见附件，请查收", attachmentCount: 1))
        XCTAssertFalse(MailComposeHelper.mentionsMissingAttachment(
            subject: "Re: 周报",
            body: "好的收到\n\n在 2026年12月16日 10:00，Alice 写道：\n> 请看附件",
            attachmentCount: 0
        ))

        // 3) mailto:?to= 查询参数合并
        let parsed = try XCTUnwrap(MailComposeHelper.parseMailtoURL(URL(string: "mailto:a@example.com?to=b@example.com,a@example.com&subject=Hi&body=Test")!))
        XCTAssertEqual(parsed.to, "a@example.com, b@example.com")
        XCTAssertEqual(parsed.subject, "Hi")
        XCTAssertEqual(parsed.body, "Test")
    }

    func testOutboxSeedModesAndReplyForwardQuotesWithSignature() throws {
        let failedJSON = """
        {
          "id": 99,
          "account": "me@example.com",
          "to": ["a@example.com"],
          "subject": "重发测试",
          "body": "原正文内容",
          "status": "failed"
        }
        """
        let failedItem = try JSONDecoder().decode(MailOutboxItem.self, from: Data(failedJSON.utf8))
        let seed = MailComposeDraftSeed.fromOutbox(failedItem)
        XCTAssertEqual(seed.mode, "edit_failed")
        XCTAssertEqual(seed.outboxID, 99)
        XCTAssertEqual(seed.body, "原正文内容")

        let msgJSON = """
        {
          "id": "m2",
          "direction": "inbound",
          "account": "me@example.com",
          "from": "Alice <alice@example.com>",
          "from_name": "Alice",
          "from_addr": "alice@example.com",
          "to": "me@example.com",
          "cc": "boss@example.com",
          "subject": "合同确认",
          "date": "2026-12-16T03:00:00Z",
          "body": "",
          "html": "<p>请确认第一版<br/>谢谢</p>"
        }
        """
        let msg = try JSONDecoder().decode(MailMessage.self, from: Data(msgJSON.utf8))
        let replySeed = MailComposeDraftSeed.reply(to: msg, all: false, selfAccount: "me@example.com", signature: "Best, demo_user")
        XCTAssertTrue(replySeed.body.contains("--\nBest, demo_user"))
        XCTAssertTrue(replySeed.body.contains("> 请确认第一版"))

        let fwdSeed = MailComposeDraftSeed.forward(msg: msg, selfAccount: "me@example.com", signature: "Best, demo_user")
        XCTAssertTrue(fwdSeed.body.contains("--\nBest, demo_user"))
        XCTAssertTrue(fwdSeed.body.contains("抄送：boss@example.com"))
        XCTAssertTrue(fwdSeed.body.contains("请确认第一版"))
    }

    func testArchivedBoxCompatibilityAndDynamicMidnightGrouping() throws {
        let json = """
        [
          {"thread_key": "t1", "id": "m1", "account": "a@example.com", "subject": "One", "box": "archived", "date": "2026-12-16T05:00:00Z"},
          {"thread_key": "t2", "id": "m2", "account": "a@example.com", "subject": "Two", "box": "trash", "date": "2026-12-15T05:00:00Z"}
        ]
        """
        let list = try JSONDecoder().decode([MailThreadSummary].self, from: Data(json.utf8))
        XCTAssertTrue(list[0].isArchived)
        XCTAssertFalse(list[0].isTrashed)
        XCTAssertTrue(list[1].isTrashed)

        let day1 = MailDateFormatter.parseISO("2026-12-16T12:00:00Z")!
        let day2 = MailDateFormatter.parseISO("2026-12-17T12:00:00Z")!
        let sectionsDay1 = MailThreadSection.group(list, now: day1)
        let sectionsDay2 = MailThreadSection.group(list, now: day2)
        XCTAssertEqual(sectionsDay1.first?.label, "今天")
        XCTAssertEqual(sectionsDay2.first?.label, "昨天")
    }

    func testOfflineCacheSearchFiltersByQueryAccountUnreadAndAttachment() async throws {
        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent("hkmail-search-test-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: tmpDir) }

        let cache = MailOfflineCache(rootURL: tmpDir)
        let respJSON = """
        {
          "tab": "all",
          "threads": [
            {"thread_key": "t1", "id": "m1", "account": "work@example.com", "from_name": "HR", "subject": "录用通知书", "snippet": "请查收", "unread": true, "has_attachments": true, "box": "inbox", "date": "2026-12-16T05:00:00Z"},
            {"thread_key": "t2", "id": "m2", "account": "home@example.com", "from_name": "快递", "subject": "包裹到达", "snippet": "已签收", "unread": false, "has_attachments": false, "box": "inbox", "date": "2026-12-16T04:00:00Z"}
          ]
        }
        """
        let snap = try JSONDecoder().decode(MailThreadsResponse.self, from: Data(respJSON.utf8))
        await cache.saveThreads(snap, tab: .all, account: "all", grouped: false, domain: "")

        let hits1 = await cache.searchCachedThreads(query: "录用", tab: .all, account: "all", unreadOnly: true, hasAttachmentOnly: true, domain: "")
        XCTAssertEqual(hits1.map(\.threadKey), ["t1"])

        let hits2 = await cache.searchCachedThreads(query: "", tab: .all, account: "home@example.com", unreadOnly: false, hasAttachmentOnly: false, domain: "")
        XCTAssertEqual(hits2.map(\.threadKey), ["t2"])
    }

    @MainActor
    func testConcurrentOptimisticRollbackDoesNotClobberSucceededAction() async throws {
        let mockSession = makeMockSession { req in
            let path = req.url?.path ?? ""
            if path.contains("t-fail") {
                let resp = HTTPURLResponse(url: req.url!, statusCode: 500, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
                return (resp, Data("{\"detail\":\"server error\"}".utf8))
            }
            let resp = HTTPURLResponse(url: req.url!, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
            return (resp, Data("{\"ok\":true}".utf8))
        }
        let auth = MailAuthManager(baseURL: URL(string: "https://mail.test.local")!, store: InMemorySessionStore(), urlSession: mockSession)
        let api = MailAPIClient(auth: auth, session: mockSession)
        let store = MailStore(auth: auth, api: api)
        let json = """
        [
          {"thread_key": "t-ok", "id": "m1", "account": "a@example.com", "subject": "OK", "box": "inbox"},
          {"thread_key": "t-fail", "id": "m2", "account": "a@example.com", "subject": "Fail", "box": "inbox"}
        ]
        """
        store.threads = try JSONDecoder().decode([MailThreadSummary].self, from: Data(json.utf8))

        await store.performThreadAction("archive", on: store.threads[0])
        XCTAssertEqual(store.threads.map(\.threadKey), ["t-fail"])

        await store.performThreadAction("archive", on: store.threads[0])
        // t-fail 失败回滚时，绝不能把已经成功归档的 t-ok 恢复回来
        XCTAssertEqual(store.threads.map(\.threadKey), ["t-fail"])
    }

    @MainActor
    func testBatchActionPushesBatchUndoRecordAndNotificationFilterBlocksPromo() async throws {
        var calledBatchActions: [String] = []
        let mockSession = makeMockSession { req in
            let path = req.url?.path ?? ""
            if path == "/api/mailbox/threads/batch",
               let body = Self.readRequestBody(req),
               let obj = try? JSONSerialization.jsonObject(with: body) as? [String: Any],
               let act = obj["action"] as? String {
                calledBatchActions.append(act)
            }
            let resp = HTTPURLResponse(url: req.url!, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
            return (resp, Data("{\"ok\":true,\"threads\":[],\"accounts\":[],\"clusters\":[],\"counts\":{},\"per_account_unread\":{}}".utf8))
        }
        let auth = MailAuthManager(baseURL: URL(string: "https://mail.test.local")!, store: InMemorySessionStore(), urlSession: mockSession)
        let api = MailAPIClient(auth: auth, session: mockSession)
        let store = MailStore(auth: auth, api: api)
        let json = """
        [
          {"thread_key": "b1", "id": "m1", "account": "a@example.com", "subject": "Important", "box": "inbox", "lane": "focus", "unread": true, "is_important": true},
          {"thread_key": "b2", "id": "m2", "account": "a@example.com", "subject": "Promo", "box": "inbox", "lane": "bundle", "unread": true, "is_important": false}
        ]
        """
        let list = try JSONDecoder().decode([MailThreadSummary].self, from: Data(json.utf8))
        XCTAssertTrue(MailStore.shouldNotifyThread(list[0]))
        XCTAssertFalse(MailStore.shouldNotifyThread(list[1]))

        store.threads = list
        store.multiSelectedIDs = Set(list.map(\.id))
        await store.performBatchAction("archive")
        XCTAssertEqual(store.undoStack.last?.undoAction, "unarchive")
        XCTAssertEqual(store.undoStack.last?.items.count, 2)

        await store.undoLastAction()
        XCTAssertEqual(calledBatchActions, ["archive", "unarchive"])
    }

    @MainActor
    func testPerAccountSignatureFallbackAndCSPLocksOutBareHTTPS() {
        let store = MailStore(auth: MailAuthManager(baseURL: URL(string: "https://mail.test.local")!, store: InMemorySessionStore()))
        store.mailSignature = "Global Sig"
        store.setSignature("Work Sig", for: "work@example.com")
        XCTAssertEqual(store.signature(for: "work@example.com"), "Work Sig")
        XCTAssertEqual(store.signature(for: "other@example.com"), "Global Sig")

        // 清理测试写入的 UserDefaults
        store.mailSignature = ""
        store.setSignature("", for: "work@example.com")

        // 验证 CSP 绝不裸放行 https:
        let csp = MailWebViewPool.contentSecurityPolicy
        XCTAssertTrue(csp.contains("img-src hkmail-res: data: cid:"))
        XCTAssertFalse(csp.contains("https:"))
    }

    @MainActor
    func testColdStartMailtoQueuedUntilWorkspaceReady() {
        let store = MailStore(auth: MailAuthManager(baseURL: URL(string: "https://mail.test.local")!, store: InMemorySessionStore()))
        var openedSeeds: [MailComposeDraftSeed] = []
        store.openComposerWindowHandler = { openedSeeds.append($0) }
        // bootstrap 尚未完成时，mailto 深链应先排队而不是立即用空账号打开
        store.handleDeepLink(URL(string: "mailto:hi@example.com?subject=ColdStart")!)
        XCTAssertTrue(openedSeeds.isEmpty)
        XCTAssertNotNil(store.pendingDeepLinkURL)
    }

    // MARK: - 10. Redesign Invariants (Sidebar Groups, Unified Outbox Selection, Keyboard Cursor, Warm HTML Shell, Focus Guard)

    func testSidebarTabGroupsCoverEveryMailTabExactlyOnce() {
        let combined = MailTab.primarySidebarTabs + MailTab.trackingSidebarTabs + MailTab.folderSidebarTabs
        XCTAssertEqual(combined.count, MailTab.allCases.count)
        XCTAssertEqual(Set(combined), Set(MailTab.allCases))
        XCTAssertEqual(MailTab.primarySidebarTabs, [.todo, .unread, .flagged, .all, .outbox])
    }

    @MainActor
    func testOutboxUnifiedSelectionSwitchesCleanlyBetweenLocalDraftAndCloud() throws {
        let tmpDir = FileManager.default.temporaryDirectory.appendingPathComponent("hkmail-outbox-sel-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: tmpDir) }

        let cache = MailOfflineCache(rootURL: tmpDir)
        let store = MailStore(
            auth: MailAuthManager(baseURL: URL(string: "https://mail.test.local")!, store: InMemorySessionStore()),
            cache: cache
        )
        let draft = MailLocalDraft(
            draftKey: "local-1",
            mode: "new",
            outboxID: nil,
            account: "me@example.com",
            to: "a@example.com",
            cc: "",
            bcc: "",
            subject: "本地草稿预览测试",
            body: "正文内容",
            replyToMsgID: "",
            attachments: [],
            updatedAt: Date(),
            syncState: "local_only",
            lastError: nil
        )
        _ = store.saveLocalDraftSync(draft)

        store.outboxSelection = .localDraft("local-1")
        XCTAssertEqual(store.selectedLocalDraft?.draftKey, "local-1")
        XCTAssertNil(store.selectedOutboxID)

        store.outboxSelection = .cloud(42)
        XCTAssertEqual(store.selectedOutboxID, 42)
        XCTAssertNil(store.selectedLocalDraftKey)

        // 删除当前选中的本地草稿时应自动清空选态
        store.outboxSelection = .localDraft("local-1")
        store.removeLocalDraft(key: "local-1")
        XCTAssertNil(store.selectedLocalDraftKey)
        XCTAssertNil(store.outboxSelection)
    }

    func testListCursorWrapsCleanlyForKeyboardNavigation() {
        XCTAssertEqual(MailListCursor.moved(current: 0, delta: 1, count: 4), 1)
        XCTAssertEqual(MailListCursor.moved(current: 3, delta: 1, count: 4), 0)
        XCTAssertEqual(MailListCursor.moved(current: 0, delta: -1, count: 4), 3)
        XCTAssertEqual(MailListCursor.moved(current: 2, delta: -1, count: 4), 1)
        XCTAssertEqual(MailListCursor.moved(current: 0, delta: 1, count: 0), 0)
    }

    func testWebViewShellHTMLUsesWarmDarkInkAndRemovesPaperPatchBorderRadius() {
        let html = MailWebViewPool.shellHTMLSourceForTesting
        XCTAssertTrue(html.contains("#efece6"), "Dark body text should use warm white #efece6")
        XCTAssertTrue(html.contains("border-radius: 0"), "Paper mode should fill reader naturally without rounded white patch")
        XCTAssertFalse(html.contains("#0066cc"), "Electric system blue links should be removed")
        XCTAssertFalse(html.contains("#5aa9ff"), "Electric blue dark links should be removed")
        XCTAssertFalse(html.contains("border-radius: 8px"), "Ugly 8px paper patch border-radius should be removed")
    }

    @MainActor
    func testFocusGuardRecognizesSettingsAndComposerWindows() {
        let settingsWin = NSWindow()
        settingsWin.contentView?.identifier = NSUserInterfaceItemIdentifier("hkmail-settings-root")
        XCTAssertTrue(MailFocusGuard.isSettingsWindow(settingsWin))
        XCTAssertTrue(MailFocusGuard.isAuxiliaryWindow(settingsWin))

        let composerWin = NSWindow()
        composerWin.contentView?.identifier = NSUserInterfaceItemIdentifier("hkmail-composer-root")
        XCTAssertTrue(MailFocusGuard.isComposerWindow(composerWin))
        XCTAssertTrue(MailFocusGuard.isAuxiliaryWindow(composerWin))

        let mainWin = NSWindow()
        mainWin.contentView?.identifier = NSUserInterfaceItemIdentifier("hkmail-main-root")
        XCTAssertFalse(MailFocusGuard.isAuxiliaryWindow(mainWin))
    }

    // MARK: - Helpers

    private static func readRequestBody(_ req: URLRequest) -> Data? {
        if let d = req.httpBody { return d }
        guard let stream = req.httpBodyStream else { return nil }
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buf = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let n = stream.read(&buf, maxLength: buf.count)
            if n > 0 { data.append(buf, count: n) } else { break }
        }
        return data.isEmpty ? nil : data
    }

    private func makeMockSession(handler: @escaping (URLRequest) throws -> (HTTPURLResponse, Data)) -> URLSession {
        MockURLProtocol.handler = handler
        let cfg = URLSessionConfiguration.ephemeral
        cfg.protocolClasses = [MockURLProtocol.self]
        return URLSession(configuration: cfg)
    }
}

private final class InMemorySessionStore: MailSessionStoring, @unchecked Sendable {
    private var session: MailStoredSession?
    func loadSession() -> MailStoredSession? { session }
    func saveSession(_ session: MailStoredSession) throws { self.session = session }
    func clearSession() { session = nil }
}

final class HakoniwaSharedSessionTests: XCTestCase {
    func testSharedSSOSaveLoadAndOIDCCookiePropagation() {
        let store = HakoniwaSharedSessionStore(inMemory: true)
        XCTAssertNil(store.load())

        let status = store.saveToken(
            "tok_oidc_abc",
            cookieName: HakoniwaSharedSession.oidcCookieName,
            serverURL: "https://hakoniwa.example.com/",
            deviceName: "MacBook"
        )
        XCTAssertEqual(status, errSecSuccess)

        let loaded = store.load(matchingServer: "https://hakoniwa.example.com")
        XCTAssertEqual(loaded?.token, "tok_oidc_abc")
        XCTAssertEqual(loaded?.cookieName, "hk_oidc_session")
        XCTAssertEqual(loaded?.isOIDC, true)
        XCTAssertEqual(loaded?.cookieHeaderValue, "hk_oidc_session=tok_oidc_abc")
        XCTAssertNil(store.load(matchingServer: "https://other.example.com"))
    }

    func testSharedSSOClearMatchingTokenDoesNotWipeFresherSession() {
        let store = HakoniwaSharedSessionStore(inMemory: true)
        _ = store.saveToken("tok_new", cookieName: "hk_session")

        // 旧会话退出/401 清理时绝不能误删别家 App 刚写入的新会话
        store.clear(matchingToken: "tok_old")
        XCTAssertEqual(store.load()?.token, "tok_new")

        // 遇到 401 时优先无感热切换共享组里的新会话
        let adopted = store.adoptFresherOrClear(expiredToken: "tok_old")
        XCTAssertEqual(adopted?.token, "tok_new")

        // 匹配当前 token 才真正清除
        XCTAssertNil(store.adoptFresherOrClear(expiredToken: "tok_new"))
        XCTAssertNil(store.load())
    }
}

private struct MockOIDCAuthorizer: MailOIDCAuthorizing {
    let callbackURL: URL
    @MainActor
    func authorize(loginURL: URL, callbackScheme: String, anchor: NSWindow?) async throws -> URL {
        callbackURL
    }
}

private final class MockURLProtocol: URLProtocol {
    static var handler: ((URLRequest) throws -> (HTTPURLResponse, Data))?

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let handler = Self.handler else {
            client?.urlProtocol(self, didFailWithError: URLError(.unknown))
            return
        }
        do {
            let (resp, data) = try handler(request)
            client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}
}
