#if targetEnvironment(simulator)
import SwiftUI
import XCTest
@testable import Hibi

/// #75 B / ref：以同一组预置帧验证首句、可用结论与最终回执。
/// 计时只界定每张截图的观察上界，需复查 xcresult 的图；不能拿状态赋值时刻冒充可见时刻。
@MainActor
final class ChatVisiblePairTests: XCTestCase {
    func testPairedVisibleScreens() async throws {
        let scene = try XCTUnwrap(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let prior = scene.keyWindow
        let window = UIWindow(windowScene: scene)
        let app = AppModel.shared
        let defaults = try XCTUnwrap(UserDefaults(suiteName: "chat-paired-\(UUID().uuidString)"))
        let life = HakoniwaModel(deferStore: PhoneDeskDeferStore(defaults: defaults), appearanceMode: .light)
        let main = ChatThreadSummary(id: 71, title: "隔离核对", pin: "main")
        life.owner = true
        life.availableModels = ["slot/chat"]
        life.pinnedThreads = [main]
        life.currentThread = main
        XCTAssertNil(life.client)
        let root = RootView().environmentObject(app).environment(life).environmentObject(app.store)
            .environmentObject(app.recorder).environmentObject(app.watch)
        window.rootViewController = UIHostingController(rootView: root)
        window.makeKeyAndVisible()
        defer {
            window.isHidden = true
            window.rootViewController = nil
            prior?.makeKey()
        }
        try await Task.sleep(for: .milliseconds(500))
        let zero = CACurrentMediaTime()
        func ms() -> Int { Int((CACurrentMediaTime() - zero) * 1000) }
        func at(_ target: Int) async throws {
            if case let gap = target - ms(), gap > 0 { try await Task.sleep(for: .milliseconds(gap)) }
        }
        func capture(_ tag: String) {
            XCTAssertTrue(window.isKeyWindow)
            let shot = UIGraphicsImageRenderer(bounds: window.bounds).image { _ in
                XCTAssertTrue(window.drawHierarchy(in: window.bounds, afterScreenUpdates: true))
            }
            let mark = "\(tag)_\(ms())ms"
            print("PAIR13 screenshot \(mark)")
            let attachment = XCTAttachment(image: shot)
            attachment.name = mark
            attachment.lifetime = .keepAlways
            add(attachment)
        }
        func frame(_ seq: Int, _ name: String, _ payload: [String: Any]) throws {
            let data = try JSONSerialization.data(withJSONObject: payload)
            let frames = try ChatSSEDecoder.parseAll("id: \(seq)\nevent: \(name)\ndata: \(String(decoding: data, as: UTF8.self))\n\n")
            let frame = try XCTUnwrap(frames.first)
            // 孤立显示测试，不触发 done 的手表/小组件写入。终态仍取自实际解码的消息。
            if case let .done(_, message) = frame {
                life.liveTurn = nil
                life.messages.append(message)
            } else {
                _ = life.applyFrame(frame)
            }
            print("PAIR13 frame \(name) \(seq) \(ms())ms")
        }
        func message(_ id: Int, _ text: String, user: Bool = false) -> [String: Any] {
            ["id": id, "thread_id": 71, "role": user ? "user" : "assistant",
             "status": "done", "parts": [["type": "text", "text": text]]]
        }
        func begin(_ id: Int, _ prompt: String) throws {
            try frame(1, "start", ["thread": ["id": 71, "title": "隔离核对", "pin": "main"],
                                    "user": message(id - 1, prompt, user: true),
                                    "assistant": ["id": id, "role": "assistant", "status": "streaming", "parts": []]])
        }
        func live(_ seq: Int, _ id: Int, _ text: String) throws {
            try frame(seq, "nijika", ["message_id": id, "text": text, "status": text.isEmpty ? "在看…" : ""])
        }

        try begin(2, "请核对四份目录，先告诉我缺件，再查所有日期是不是 05-20。")
        try await at(180); try live(2, 2, "")
        try await at(380); try live(3, 2, "收到。")
        try await at(650); capture("01_workFirst")
        try await at(800); life.selectedTab = .today
        // Page and tab chrome animate independently. Sample a settled non-chat screen
        // before delivering the useful turn, not the first caption change.
        try await Task.sleep(for: .milliseconds(400))
        capture("02a_todayBeforeUseful")
        try live(4, 2, "收到。 缺第 4 份。")
        XCTAssertTrue(life.liveTurn?.text.contains("缺第 4 份") == true)
        try await Task.sleep(for: .milliseconds(300))
        capture("02b_todayAfterUseful")
        life.selectedTab = .chat
        try await Task.sleep(for: .milliseconds(400))
        capture("03_workUseful")
        try await at(2800); try frame(5, "done", ["message": message(2, "收到。 缺第 4 份。 日期还没核完。")])
        try await at(3040); capture("04_forwardEnd")
        let chat = ms()
        print("PAIR13 shortStart \(chat)ms")
        try begin(4, "下午 5:20 用二十四小时制怎么写？")
        try await at(chat + 180); try live(2, 4, "")
        try await at(chat + 380); try live(3, 4, "嗯。")
        try await at(chat + 650); capture("05_shortFirst")
        try await at(chat + 1080); try live(4, 4, "嗯。 17:20")
        try await at(chat + 1330); capture("06_shortUseful")
        try await at(chat + 1680); try frame(5, "done", ["message": message(4, "嗯。 17:20，也就是下午五点二十。")])
        try await at(chat + 1930); capture("07_shortEnd")
        life.draft = "正准备再写一句"
        life.selectedTab = .today
        try await at(chat + 2530)
        let docs = [1:"05-20", 2:"05-19", 3:"05-20"]
        let missing = try XCTUnwrap((1...4).first { docs[$0] == nil })
        let wrong = try XCTUnwrap(docs.first { $0.value != "05-20" }?.key)
        print("PAIR13 syntheticCalculation \(ms())ms")
        let receipt = "核对完了：缺第 \(missing) 份；第 \(wrong) 份日期不符。"
        life.messages.append(ChatMessage(id: 5, role: "assistant", parts: [ChatPart(type: "text", text: receipt)]))
        try await at(chat + 2800); capture("08_hiddenReceipt")
        try await at(chat + 3260); life.selectedTab = .chat
        try await at(chat + 3650); capture("09_delivered")
        XCTAssertEqual(life.messages.map(\.id), [1, 2, 3, 4, 5])
        XCTAssertEqual(life.messages.last?.plainText, "核对完了：缺第 4 份；第 2 份日期不符。")
        XCTAssertEqual(life.draft, "正准备再写一句")
        XCTAssertNil(life.client)
    }
}
#endif
