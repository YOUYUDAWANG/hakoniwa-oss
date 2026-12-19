import XCTest
@testable import Hibi

final class LifeTests: XCTestCase {
    func testBase64URLRoundTrip() {
        let raw = Data([0xff, 0xef, 0x00, 0x10])
        let text = Base64URL.encode(raw)
        XCTAssertFalse(text.contains("+") || text.contains("/") || text.contains("="))
        XCTAssertEqual(Base64URL.decode(text), raw)
    }

    func testWebAuthnAssertionShape() {
        let json = WebAuthnJSON.assertion(
            credentialID: Data("cred".utf8),
            clientDataJSON: Data("client".utf8),
            authenticatorData: Data("auth".utf8),
            signature: Data("sig".utf8),
            userHandle: nil
        )
        XCTAssertEqual(json["type"] as? String, "public-key")
        XCTAssertEqual(json["id"] as? String, json["rawId"] as? String)
        let response = json["response"] as? [String: Any]
        XCTAssertEqual(response?["clientDataJSON"] as? String, Base64URL.encode(Data("client".utf8)))
        XCTAssertNil(response?["userHandle"])
    }

    func testSSEParserSplitsEventsAndDropsComments() {
        var parser = SSEParser()
        XCTAssertNil(parser.consume(": keepalive"))
        XCTAssertNil(parser.consume("event: run"))
        XCTAssertNil(parser.consume("data: {\"status\":\"running\"}"))
        let event = parser.consume("")
        XCTAssertEqual(event, SSEEvent(event: "run", data: "{\"status\":\"running\"}"))
        XCTAssertNil(parser.consume(""))
    }

    func testPulseTodayAndDeskDecode() throws {
        let pulse = try LifeJSON.decode(Pulse.self, from: Data("""
        {"today":"2026-11-09","tensions":[{"kind":"goal_stall","severity":"high","title":"两个目标要核对","detail":"日语","action":"先看记录","href":"#/goals"}],"focus":{"active_goals":2}}
        """.utf8))
        XCTAssertEqual(pulse.tensions.first?.severity, "high")

        let today = try LifeJSON.decode(TodayBoard.self, from: Data("""
        {"today":"2026-11-09","waiting":[{"id":11,"text":"回填对话","project":"箱庭"}],"goals":[{"id":3,"title":"日语","days_left":-2,"late":true,"days_quiet":9}]}
        """.utf8))
        XCTAssertEqual(today.waiting.first?.text, "回填对话")
        XCTAssertEqual(today.goals.first?.daysLeft, -2)

        let desk = try LifeJSON.decode(ButlerDesk.self, from: Data("""
        {"pending":[{"id":4,"title":"要不要记下来","why":"你刚说的","status":"open","result":null,"action":{"type":"inquire"}}],
         "inflight":[],"recent":[{"id":2,"title":"记下了午饭","why":"","status":"done","result":"已记下","action":{"type":"add"}}],
         "chat_turns":[{"id":9,"job":"ask","status":"done","answer":"先看日语","display_input":"现在做什么","root_id":9,"error":null}]}
        """.utf8))
        XCTAssertTrue(desk.pending.first?.isQuestion == true)
        XCTAssertEqual(desk.chatTurns.first?.displayInput, "现在做什么")
    }

    func testNativeTabsAndSpacesCoverCompleteMobileSuite() {
        XCTAssertEqual(AppTab.allCases.map(\.title), ["聊天", "今天", "工坊"])
        XCTAssertEqual(MuseSpaceKind.allCases.map(\.title), ["待定与推进", "今天", "账本", "足迹与复盘", "邮箱", "项目", "自留地", "画桌"])
        XCTAssertEqual(HakoniwaAppearanceMode.allCases.map(\.title), ["自动", "暖纸", "暖黑", "壁纸"])
    }

    func testFailureCopyHidesTransportDetail() {
        XCTAssertEqual(LifeFailure.http(403, "需要 sealed 作用域").errorDescription, "看这部分要带 sealed 的 key，或用通行密钥登录。")
        XCTAssertEqual(LifeFailure.http(403, "需要本人登录").errorDescription, "这步要你本人。用通行密钥登录后再定。")
    }
}
