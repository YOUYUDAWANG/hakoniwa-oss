import Foundation
import XCTest
@testable import Yinqi

final class PlaylistWriteSemanticsTests: XCTestCase {
    func testPlaylistDetailDecodesWaitingAndLegacyPayloadWithoutWaiting() throws {
        let playlistJSON = #"{"id":"pl-1","name":"深夜散步","songCount":2}"#
        let detailJSON = Data("""
        {
          "playlist": \(playlistJSON),
          "songs": [],
          "waiting": [
            {"id": 7, "title": "夜に駆ける", "artist": "YOASOBI", "status": "waiting", "message": "正在匹配无损源", "since": "2026-12-14T10:00:00Z"},
            {"id": 8, "title": "春を告げる", "artist": "yama", "status": "failed", "message": "找不到可用源", "since": "2026-12-14T10:01:00Z"}
          ]
        }
        """.utf8)
        let detail = try JSONDecoder().decode(PlaylistDetailResponse.self, from: detailJSON)
        XCTAssertEqual(detail.playlist.id, "pl-1")
        XCTAssertEqual(detail.waiting.count, 2)
        XCTAssertEqual(detail.waiting[0].id, 7)
        XCTAssertFalse(detail.waiting[0].isFailed)
        XCTAssertTrue(detail.waiting[1].isFailed)
        XCTAssertEqual(detail.waiting[1].displayMessage, "入库没有完成：找不到可用源")

        let legacyJSON = Data("""
        {"playlist": \(playlistJSON), "songs": []}
        """.utf8)
        let legacy = try JSONDecoder().decode(PlaylistDetailResponse.self, from: legacyJSON)
        XCTAssertEqual(legacy.waiting, [])
    }

    func testProtectedAndGeneratedPlaylistPolicyIsDistinctFromEditablePlaylists() {
        func playlist(_ name: String) -> Playlist {
            Playlist(id: name, name: name, songCount: 0, duration: nil, coverArt: nil, comment: nil, songIds: nil)
        }
        XCTAssertEqual(PlaylistWritePolicy.resolve(playlist("虹夏带来的")), .protectedSystem)
        XCTAssertEqual(PlaylistWritePolicy.resolve(playlist("🟠 深夜 Mix")), .generatedMix)
        XCTAssertEqual(PlaylistWritePolicy.resolve(playlist("🟡 金属 Mix")), .generatedMix)
        XCTAssertEqual(PlaylistWritePolicy.resolve(playlist("🔵 爵士 Mix")), .generatedMix)
        XCTAssertEqual(PlaylistWritePolicy.resolve(playlist("Artist Radio: YOASOBI")), .generatedMix)
        XCTAssertEqual(PlaylistWritePolicy.resolve(playlist("我的歌单")), .editable)
        XCTAssertFalse(PlaylistWritePolicy.resolve(playlist("虹夏带来的")).canReceiveSongs)
        XCTAssertTrue(PlaylistWritePolicy.resolve(playlist("我的歌单")).canRemoveSongs)
        XCTAssertNotNil(PlaylistWritePolicy.resolve(playlist("虹夏带来的")).systemNote)
    }

    func testCreateReportSeparatesConfirmedWritesQueuedIngestAndFailures() {
        let playlist = Playlist(id: "pl-new", name: "夜车", songCount: 2, duration: nil, coverArt: nil, comment: nil, songIds: nil)
        let report = PlaylistCreateReport(
            playlist: playlist,
            requestedSongCount: 5,
            confirmedAddedCount: 2,
            queuedOnlineCount: 2,
            failedItems: [PlaylistSongWriteFailure(songID: "s-x", title: "失败歌", reason: "提交入库失败")],
            catalogSynced: false
        )
        let message = report.feedbackMessage()
        XCTAssertTrue(message.contains("已加入 2 首"))
        XCTAssertTrue(message.contains("2 首入库后自动加入"))
        XCTAssertTrue(message.contains("1 首未加入"))
        XCTAssertTrue(message.contains("曲库刷新还没完成"))
        XCTAssertFalse(message.contains("已加入 5 首"))
        XCTAssertTrue(report.hasIncompleteWrites)
    }

    func testPlaylistOrderingHashAndMovePreserveDuplicateRows() throws {
        let ids = ["so1", "so2", "so1"]
        XCTAssertTrue(PlaylistOrdering.matchesSnapshot(ids, server: ids))
        XCTAssertFalse(PlaylistOrdering.matchesSnapshot(ids, server: ["so2", "so1", "so1"]))
        XCTAssertEqual(
            PlaylistOrdering.orderHash(songIDs: ids),
            "ce62b9ac519eb276af64deb46b6aa5b0c224ed838e2c5ce2c180899aafaf3ddc"
        )
        XCTAssertEqual(PlaylistOrdering.moving(ids, from: 0, to: 2), ["so2", "so1", "so1"])
        XCTAssertEqual(PlaylistOrdering.moving(ids, from: 2, to: 0), ["so1", "so1", "so2"])
        XCTAssertNil(PlaylistOrdering.moving(ids, from: 0, to: 3))

        let response = try JSONDecoder().decode(
            PlaylistEditResponse.self,
            from: Data(#"{"ok":true,"moved":false,"verified":false,"conflict":true,"detail":"顺序已变"}"#.utf8)
        )
        XCTAssertEqual(response.moved, false)
        XCTAssertEqual(response.conflict, true)
        XCTAssertEqual(response.detail, "顺序已变")
    }

    func testAdditionReceiptTreatsZeroAsConfirmedExistingButNilAsNotConfirmed() throws {
        let existing = try JSONDecoder().decode(PlaylistEditResponse.self, from: Data(#"{"ok":true,"added":0}"#.utf8))
        XCTAssertTrue(existing.confirmsAddition)
        XCTAssertEqual(existing.added, 0)

        let missingReceipt = try JSONDecoder().decode(PlaylistEditResponse.self, from: Data(#"{"ok":true}"#.utf8))
        XCTAssertFalse(missingReceipt.confirmsAddition)
    }
}
