#if os(macOS)
import Foundation
import XCTest
@testable import Yinqi

@MainActor
final class MacSearchStateTests: XCTestCase {
    private func response(q: String, artists: [String], warnings: [String] = [], pending: [String] = [], provider: String = "netease") throws -> OnlineSearchResponse {
        let cards = artists.map { #"{"id":"a-\#($0)","title":"\#($0)","provider":"\#(provider)"}"# }.joined(separator: ",")
        let json = """
        {"q":"\(q)","online":{"artists":[\(cards)],"warnings":\(jsonArray(warnings)),"pending":\(jsonArray(pending))}}
        """
        return try JSONDecoder().decode(OnlineSearchResponse.self, from: Data(json.utf8))
    }

    private func jsonArray(_ items: [String]) -> String {
        "[" + items.map { "\"\($0)\"" }.joined(separator: ",") + "]"
    }

    func testApplyAcceptsMatchingIdentityAndResolvesComplete() throws {
        let state = MacSearchState()
        let gen = state.generation
        let res = try response(q: "夜に駆ける", artists: ["YOASOBI"])
        state.applyOnlineSearchResult(res, expectedQuery: "夜に駆ける", expectedSource: .all, currentQuery: "夜に駆ける", generation: gen)
        XCTAssertEqual(state.onlineArtists.map(\.title), ["YOASOBI"])
        XCTAssertEqual(state.onlineState, .complete)
        XCTAssertEqual(state.searchedOnlineFor, "夜に駆ける")
    }

    func testApplyRejectsStaleGenerationAndMismatchedQuery() throws {
        let state = MacSearchState()
        let staleGen = state.generation
        state.cancelOnlineSearch()
        let res = try response(q: "夜に駆ける", artists: ["YOASOBI"])
        state.applyOnlineSearchResult(res, expectedQuery: "夜に駆ける", expectedSource: .all, currentQuery: "夜に駆ける", generation: staleGen)
        XCTAssertTrue(state.onlineArtists.isEmpty)

        let gen = state.generation
        state.applyOnlineSearchResult(res, expectedQuery: "夜に駆ける", expectedSource: .all, currentQuery: "怪物", generation: gen)
        XCTAssertTrue(state.onlineArtists.isEmpty)

        state.applyOnlineSearchResult(res, expectedQuery: "夜に駆ける", expectedSource: .netease, currentQuery: "夜に駆ける", generation: gen)
        XCTAssertTrue(state.onlineArtists.isEmpty)
    }

    func testApplyRejectsResponseForDifferentServerQuery() throws {
        let state = MacSearchState()
        let res = try response(q: "旧查询", artists: ["YOASOBI"])
        state.applyOnlineSearchResult(res, expectedQuery: "新查询", expectedSource: .all, currentQuery: "新查询", generation: state.generation)
        XCTAssertTrue(state.onlineArtists.isEmpty)
    }

    func testPendingKeepsLoadingAndWarningsWithEmptyResultsResolveFailed() throws {
        let state = MacSearchState()
        let gen = state.generation
        let pending = try response(q: "q", artists: ["YOASOBI"], pending: ["qq"])
        state.applyOnlineSearchResult(pending, expectedQuery: "q", expectedSource: .all, currentQuery: "q", generation: gen)
        XCTAssertEqual(state.onlineState, .loading)
        XCTAssertEqual(state.pendingSources, ["QQ音乐"])

        let warned = try response(q: "q", artists: [], warnings: ["netease 超时"])
        state.applyOnlineSearchResult(warned, expectedQuery: "q", expectedSource: .all, currentQuery: "q", generation: gen)
        XCTAssertEqual(state.onlineState, .failed)
    }

    func testPartialFailureKeepsSuccessfulSourceResultsComplete() throws {
        let state = MacSearchState()
        let res = try response(q: "q", artists: ["YOASOBI"], warnings: ["qq 超时"])
        state.applyOnlineSearchResult(res, expectedQuery: "q", expectedSource: .all, currentQuery: "q", generation: state.generation)
        XCTAssertEqual(state.onlineState, .complete)
        XCTAssertEqual(state.onlineArtists.count, 1)
        XCTAssertEqual(state.warnings, ["qq 超时"])
    }

    func testSourceFilterNarrowsCardsToChosenProvider() throws {
        let state = MacSearchState()
        state.selectedSource = .netease
        let res = try response(q: "q", artists: ["YOASOBI"], provider: "qq")
        state.applyOnlineSearchResult(res, expectedQuery: "q", expectedSource: .netease, currentQuery: "q", generation: state.generation)
        XCTAssertTrue(state.onlineArtists.isEmpty, "选择了 netease 来源时，qq 的结果卡片必须被过滤掉")
    }

    func testOnlineSearchStateResolveMatrix() throws {
        let decode: (String) throws -> OnlineSearchBucket = { json in
            try JSONDecoder().decode(OnlineSearchBucket.self, from: Data(json.utf8))
        }
        XCTAssertEqual(MacOnlineSearchState.resolve(try decode(#"{"available":false}"#)), .failed)
        XCTAssertEqual(MacOnlineSearchState.resolve(try decode(#"{"pending":["qq"]}"#)), .loading)
        XCTAssertEqual(MacOnlineSearchState.resolve(try decode(#"{"warnings":["x"]}"#)), .failed)
        XCTAssertEqual(MacOnlineSearchState.resolve(try decode(#"{}"#)), .complete)
    }
}

#endif
