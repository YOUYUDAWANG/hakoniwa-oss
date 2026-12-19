import XCTest
@testable import Hibi

@MainActor
final class T3ReplyDraftTests: XCTestCase {
    private func attachment(_ id: String) -> T3ThreadDetailView.T3LocalAttachment {
        .init(uploaded: .init(id: id), thumbnail: nil)
    }

    func testLateFailureKeepsNewAttachmentAndBothDrafts() throws {
        var draft = T3ReplyDraft()
        draft.editor.text = " 原话 "
        draft.editor.attachments = [attachment("a")]
        let old = try XCTUnwrap(draft.take())
        XCTAssertNil(draft.take())
        draft.editor.attachments = [attachment("b")]
        draft.keep(old, after: LifeFailure.http(409, ""))
        XCTAssertEqual(draft.editor.text, "")
        XCTAssertEqual(draft.editor.attachments.map(\.id), ["b"])
        XCTAssertEqual(draft.saved.first?.note, "运行已变化，未发送")
        let newer = draft.editor.id
        draft.edit(old.id)
        XCTAssertEqual(draft.editor.text, " 原话 ")
        XCTAssertEqual(draft.editor.attachments.map(\.id), ["a"])
        draft.edit(newer)
        XCTAssertEqual(draft.editor.attachments.map(\.id), ["b"])
        XCTAssertEqual(draft.saved.first?.id, old.id)
    }

    func testOutOfOrderReceiptsAndConcurrentUploadNeverResend() throws {
        var draft = T3ReplyDraft()
        draft.editor.text = "第一条"
        let first = try XCTUnwrap(draft.take())
        draft.editor.text = "第二条"
        let second = try XCTUnwrap(draft.take())
        draft.editor.text = "正在编辑"
        draft.uploads += 1
        draft.keep(second, after: LifeFailure.http(502, "uncertain_delivery"))
        draft.keep(first, after: URLError(.timedOut))
        draft.edit(first.id)
        XCTAssertNil(draft.take())
        XCTAssertEqual(draft.editor.text, "正在编辑")
        XCTAssertEqual(draft.saved.map(\.id), [second.id, first.id])
        XCTAssertTrue(draft.saved.allSatisfy { $0.note.contains("先核对") })
        draft.editor.attachments = [attachment("upload")]
        draft.uploads -= 1
        draft.edit(first.id)
        XCTAssertEqual(draft.editor.text, "第一条")
        XCTAssertEqual(draft.saved.last?.text, "正在编辑")
        XCTAssertEqual(draft.saved.last?.attachments.map(\.id), ["upload"])
    }

    func testLateFailureBelongsOnlyToOriginalDeviceThreadAndSession() throws {
        let life = HakoniwaModel(appearanceMode: .light)
        let origin = T3ReplyDraft.Key(environment: "mac", thread: "same", epoch: 1)
        let other = T3ReplyDraft.Key(environment: "wsl", thread: "same", epoch: 1)
        life.t3DraftsByThread[origin, default: .init()].editor.text = "原始"
        let old = try XCTUnwrap(life.t3DraftsByThread[origin]?.take())
        life.t3DraftsByThread[other, default: .init()].editor.text = "另一台"
        life.t3DraftsByThread[origin]?.keep(old, after: LifeFailure.http(409, ""))
        XCTAssertEqual(life.t3DraftsByThread[other]?.editor.text, "另一台")
        XCTAssertEqual(life.t3DraftsByThread[other]?.saved.count, 0)
        XCTAssertEqual(life.t3DraftsByThread[origin]?.saved.first?.text, "原始")
        XCTAssertNil(life.t3DraftsByThread[.init(environment: "mac", thread: "next", epoch: 1)])
        XCTAssertNil(life.t3DraftsByThread[.init(environment: "mac", thread: "same", epoch: 2)])
    }
}

extension T3ReplyDraftTests {
    func testQuestionIdentityChangesEvenWhenIDsMatchAndFreeTextIsNotApproval() throws {
        let raw = #"{"kind":"user_input","request_id":"A","request_version":"v1","is_approval":false,"questions":[{"id":"size","question":"字号？"}]}"#
        let original = try LifeJSON.decode(T3PendingRequest.self, from: Data(raw.utf8))
        XCTAssertTrue(original.canRespond)
        XCTAssertFalse(original.isApproval)
        XCTAssertTrue(original.effectiveOptions.isEmpty)
        var next = original
        next.requestVersion = "v2"
        XCTAssertNotEqual(original, next)
        let body = try original.responseBody(environment: "home", answers: ["size": "16"])
        XCTAssertEqual(body["request_id"] as? String, "A")
        XCTAssertEqual(body["request_version"] as? String, "v1")
        XCTAssertEqual(body["answers"] as? [String: String], ["size": "16"])
        XCTAssertNil(body["decision"])
        XCTAssertThrowsError(try next.responseBody(environment: "home", decision: "accept"))
        XCTAssertThrowsError(try next.responseBody(environment: "home", answers: ["other": "16"]))
        XCTAssertThrowsError(try next.responseBody(environment: "", answers: ["size": "16"]))
        next.requestVersion = ""
        XCTAssertFalse(next.canRespond)
        let approval = try LifeJSON.decode(T3PendingRequest.self, from: Data(
            #"{"request_id":"A","request_version":"v3","is_approval":true,"prompt":"继续吗？","options":["同意","拒绝"]}"#.utf8))
        XCTAssertThrowsError(try approval.responseBody(environment: "home", answers: ["size": "16"]))
        XCTAssertEqual(try approval.responseBody(environment: "home", decision: "decline")["decision"] as? String, "decline")
    }

    func testQuickReplyNeverDowngradesAnOldQuestionToSupplement() throws {
        func notice(event: String = "waiting", id: String? = "A", version: String? = "v1") -> NotificationActionPayload {
            .init(actionID: ActionableNotificationManager.t3ReplyAction, userText: "先改标题",
                  notificationID: "x", decisionID: nil, chatThreadID: nil, t3ThreadID: "t",
                  t3EnvID: "home", t3RequestID: id, t3Event: event, urlString: nil, t3RequestVersion: version)
        }
        let explicit = try notice().t3Submission()
        XCTAssertEqual(explicit.path, "api/t3/threads/t/respond")
        XCTAssertEqual(explicit.body, ["environment_id": "home", "request_id": "A",
                                       "request_version": "v1", "feedback": "先改标题"])
        XCTAssertThrowsError(try notice(id: nil).t3Submission())
        XCTAssertThrowsError(try notice(version: nil).t3Submission())
        XCTAssertThrowsError(try notice(event: "completed").t3Submission())
        let plain = try notice(event: "completed", id: nil, version: nil).t3Submission()
        XCTAssertEqual(plain.path, "api/t3/threads/t/send")
        XCTAssertEqual(plain.body, ["environment_id": "home", "message": "先改标题", "mode": "auto"])

        var draft = T3ReplyDraft()
        draft.editor.text = "新补充"
        draft.keepAnswer(" 先改标题 ", after: LifeFailure.http(409, "问题已变化"))
        XCTAssertEqual(draft.editor.text, "新补充")
        XCTAssertEqual(draft.saved.first?.text, " 先改标题 ")
    }
}

extension T3ReplyDraftTests {
    private func pending(_ questions: [[String: Any]]) throws -> T3PendingRequest {
        let json: [String: Any] = ["request_id": "R", "request_version": "v1",
            "questions": questions, "options": ["可能截断的节选"]]
        return try LifeJSON.decode(T3PendingRequest.self, from: JSONSerialization.data(withJSONObject: json))
    }

    func testAnswerUsesFullQuestionValueAndDisambiguatesDuplicateLabels() throws {
        let stem = String(repeating: "长", count: 160)
        let wire = " " + stem + "B "
        let choices = [["label": "同名", "value": stem + "A"], ["label": "同名", "value": wire]]
        let p = try pending([["id": "q", "question": "哪种？", "options": ["同名","同名"],
                              "option_items": choices, "allow_custom_answer": false]])
        let q = try XCTUnwrap(p.questions.first)
        XCTAssertTrue(p.canRespond)
        XCTAssertFalse(q.allowCustomAnswer)
        let second = p.effectiveOptions[1]
        XCTAssertNotEqual(q.caption(for: q.optionItems[0]), q.caption(for: second))
        let body = try p.responseBody(environment: "home", answers: ["q": .single(second.value)])
        XCTAssertEqual(body["answers"] as? [String: String], ["q": wire])
        XCTAssertThrowsError(try p.responseBody(environment: "home", answers: ["q": "同名"]))
        let preview = try pending([["id": "q", "question": "选哪个？", "options": ["同名", "同名"]]])
        XCTAssertFalse(preview.canRespond)
        let conflict = try pending([["id": "q", "question": "旧版歧义", "option_items": choices, "requires_full_form": true]])
        XCTAssertFalse(conflict.canRespond)
        let duplicate = try pending([["id": "q", "question": "相同原值", "option_items": [choices[0], choices[0]]]])
        XCTAssertFalse(duplicate.canRespond)
    }

    func testAllRequiredAnswersAndMultiSelectKeepWireShape() throws {
        var questions: [[String: Any]] = (1...8).map { ["id":"q\($0)", "question":"题\($0)"] }
        questions.append(["id": "q9", "question": "再选两项", "required": true,
                          "multi_select": true, "min_selections": 2, "allow_custom_answer": false,
                          "option_items": [["label": "甲", "value": "a, b"], ["label": "乙", "value": "c"]]])
        questions.append(["id": "optional", "question": "还想补充吗？", "required": false])
        let p = try pending(questions)
        var answers: [String: T3Answer] = [:]
        for i in 1...8 { answers["q\(i)"] = "已答" }
        XCTAssertThrowsError(try p.responseBody(environment: "home", answers: answers))
        answers["q9"] = .multiple([])
        XCTAssertFalse(p.acceptsAnswers(answers))
        var unconstrained = questions[8]
        unconstrained["required"] = nil
        let emptySelection = try pending([unconstrained])
        XCTAssertTrue(emptySelection.acceptsAnswers(["q9": .multiple([])]))
        XCTAssertFalse(emptySelection.acceptsAnswers([:]))
        answers["q9"] = .multiple(["a, b"])
        XCTAssertFalse(p.acceptsAnswers(answers))
        answers["q9"] = .multiple(["a, b", "a, b"])
        XCTAssertFalse(p.acceptsAnswers(answers))
        answers["q9"] = .multiple(["a, b", "c"])
        let body = try p.responseBody(environment: "home", answers: answers)
        let result = try XCTUnwrap(body["answers"] as? [String: Any])
        XCTAssertEqual(result.count, 9)
        XCTAssertEqual(result["q9"] as? [String], ["a, b", "c"])
        answers["q3"] = "   "
        XCTAssertFalse(p.acceptsAnswers(answers))
    }
}

extension T3ReplyDraftTests {
    func testChatWorkshopLinkRetainsExactEnvironmentWithoutChangingConversation() throws {
        let raw = """
        {"id":7,"role":"assistant","parts":[
          {"type":"goto","page":"workshop","label":"工坊","thread_id":"same","env_id":"home"},
          {"type":"goto","page":"workshop","label":"工坊","thread_id":"same","env_id":"away"},
          {"type":"goto","page":"workshop","thread_id":"same"},
          {"type":"goto","page":"economy","thread_id":28}
        ],"status":"done"}
        """
        let links = try LifeJSON.decode(ChatMessage.self, from: Data(raw.utf8)).gotoTargets
        XCTAssertEqual(links.map { $0.workshop?.environmentId }, ["home", "away", nil, nil])
        let model = HakoniwaModel(appearanceMode: .light)
        let before = model.selectedTab
        model.openT3Thread(try XCTUnwrap(links[1].workshop))
        XCTAssertEqual(model.activeT3FullWorkbench?.threadId, "same")
        XCTAssertEqual(model.activeT3FullWorkbench?.environmentId, "away")
        XCTAssertEqual(model.selectedTab, before)
        XCTAssertEqual(links.last?.target, "economy")
    }
}
