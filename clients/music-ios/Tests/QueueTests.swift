import Foundation
import XCTest
@testable import Yinqi

final class QueueTests: XCTestCase {
    func testQueueNavigationAndRestoringSavedPosition() throws {
        let defaults = try XCTUnwrap(UserDefaults(suiteName: "YinqiTests.\(UUID())"))
        defer { defaults.removeObject(forKey: "playback.queue") }
        let storage = PlaybackStorage(defaults: defaults)
        let queue = QueueSnapshot(songs: [testSong("one"), testSong("two"), testSong("three")], index: 1, position: 178.25)
        storage.save(queue)
        let restored = storage.load()
        XCTAssertEqual(restored, queue)
        XCTAssertEqual(restored.current?.id, "two")
        XCTAssertEqual(restored.previous?.id, "one")
        XCTAssertEqual(restored.next?.id, "three")
        XCTAssertEqual(restored.moving(to: 0)?.position, 0)
        XCTAssertNil(restored.moving(to: -1))
        XCTAssertNil(restored.moving(to: 3))
    }

    func testQueueRestoresMissingOrOutOfRangeSnapshots() throws {
        XCTAssertEqual(QueueSnapshot.restore(from: nil), .empty)
        XCTAssertEqual(QueueSnapshot.restore(from: Data("not JSON".utf8)), .empty)
        let song = testSong("one")
        let encodedSong = String(decoding: try JSONEncoder().encode(song), as: UTF8.self)
        let old = Data("""
        {"songs":[\(encodedSong)],"index":22,"position":-3}
        """.utf8)
        XCTAssertEqual(QueueSnapshot.restore(from: old), QueueSnapshot(songs: [song], index: 0))
    }

    func testProfileUsesSaverOnCellularAndExpensivePaths() {
        let wifi = NetworkKind.classify(connected: true, cellular: false, wifi: true, expensive: false, wired: false)
        XCTAssertEqual(wifi, .wifi)
        XCTAssertEqual(wifi.profile.rawValue, "ios")
        let cellular = NetworkKind.classify(connected: true, cellular: true, wifi: false, expensive: true, wired: false)
        XCTAssertEqual(cellular, .cellular)
        XCTAssertEqual(cellular.profile.rawValue, "ios-saver")
        let hotspot = NetworkKind.classify(connected: true, cellular: false, wifi: true, expensive: true, wired: false)
        XCTAssertEqual(hotspot, .expensive)
        XCTAssertEqual(hotspot.profile, .saver)
        XCTAssertEqual(NetworkKind.classify(connected: false, cellular: false, wifi: false, expensive: false, wired: false), .offline)
    }
}

func testSong(_ id: String, suffix: String? = "flac") -> Song {
    Song(id: id, title: id, artist: "Artist", album: "Album", duration: 210, suffix: suffix, bitRate: 850, coverArt: nil)
}
