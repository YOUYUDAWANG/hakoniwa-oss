import XCTest
@testable import HakoniwaClientInvariants

final class ClientInvariantsPropertyTests: XCTestCase {

    func testChatAuthEpochAndStopTurnRandomizedStateMachine() {
        var rng = SplitMix64(seed: 20261206)
        for _ in 0..<200 {
            var st = ChatAuthTurnState()
            var inflightRefreshes: [(authEpoch: Int, gen: Int, owner: Bool)] = []
            var inflightStops: [UUID] = []

            for _ in 0..<40 {
                switch rng.next() % 7 {
                case 0:
                    let tok = st.beginRefresh()
                    inflightRefreshes.append((tok.authEpoch, tok.gen, st.isOwner))
                case 1:
                    let tok = st.loginWithPasskey()
                    inflightRefreshes.append((tok.authEpoch, tok.gen, true))
                case 2:
                    st.logout()
                    // 不变量：logout 后立刻无隐私态、无运行流
                    XCTAssertFalse(st.isOwner)
                    XCTAssertFalse(st.hasPrivateData)
                    XCTAssertFalse(st.running)
                    XCTAssertNil(st.activeStreamToken)
                case 3:
                    if !inflightRefreshes.isEmpty {
                        let i = Int(rng.next() % UInt64(inflightRefreshes.count))
                        let req = inflightRefreshes.remove(at: i)
                        let applied = st.finishRefresh(token: (req.authEpoch, req.gen), owner: req.owner, privateData: true)
                        if req.authEpoch != st.authEpoch {
                            XCTAssertFalse(applied, "过期 authEpoch 的回包绝不可写入状态")
                        }
                        if !st.isOwner {
                            XCTAssertFalse(st.hasPrivateData, "未登录态绝不可持有隐私数据")
                        }
                    }
                case 4:
                    let tok = st.startTurn(threadID: Int(rng.next() % 5) + 1)
                    if rng.next() % 2 == 0 { inflightStops.append(tok) }
                case 5:
                    if !inflightStops.isEmpty {
                        let i = Int(rng.next() % UInt64(inflightStops.count))
                        let tok = inflightStops.remove(at: i)
                        let activeBefore = st.activeStreamToken
                        let stopped = st.finishStopTurn(for: tok)
                        if activeBefore != tok {
                            XCTAssertFalse(stopped, "旧 stopTurn 误杀了后续新流")
                            XCTAssertEqual(st.activeStreamToken, activeBefore)
                        }
                    }
                default:
                    if st.running {
                        XCTAssertNotNil(st.activeStreamToken)
                        XCTAssertNotNil(st.liveThreadID)
                    } else {
                        XCTAssertNil(st.activeStreamToken)
                    }
                }
            }
        }
    }

    func testMusicQueueShuffleDuplicateMultisetAndSingleTrackOutroInvariant() {
        var rng = SplitMix64(seed: 20261207)
        for _ in 0..<200 {
            var q = MusicQueueState()
            let count = Int(rng.next() % 10) + 1
            // 刻意制造重复 songID（如同一首歌两次入队）
            let initial = (0..<count).map { _ in QueueItem(songID: "song-\(rng.next() % 3)") }
            q.replaceQueue(initial, startIndex: Int(rng.next() % UInt64(count)))

            for _ in 0..<30 {
                switch rng.next() % 5 {
                case 0:
                    q.toggleShuffle(using: &rng)
                case 1:
                    q.clearUpcomingQueue()
                case 2:
                    if !q.songs.isEmpty {
                        q.removeItem(at: Int(rng.next() % UInt64(q.songs.count)))
                    }
                case 3:
                    let modes: [RepeatMode] = [.off, .one, .all]
                    q.repeatMode = modes[Int(rng.next() % 3)]
                default:
                    break
                }

                // 不变量 1：非空队列索引恒合法
                if !q.songs.isEmpty {
                    XCTAssertTrue(q.songs.indices.contains(q.index))
                }
                // 不变量 2：shuffle 开启时，unshuffledSongs 与 songs 必须是同一 entryID 多重集（删歌后取消 shuffle 永不复活）
                if q.shuffleEnabled {
                    XCTAssertEqual(Set(q.songs.map(\.entryID)), Set(q.unshuffledSongs.map(\.entryID)))
                    XCTAssertEqual(q.songs.count, q.unshuffledSongs.count)
                }
                // 不变量 3：单曲队列 .all 绝不触发跨曲淡出
                if q.songs.count <= 1 {
                    XCTAssertFalse(q.shouldAutoMixOutro)
                }
            }
        }
    }

    func testYinqiSongScopedArtAndOptimisticToggleInvariants() {
        var rng = SplitMix64(seed: 20261208)
        for _ in 0..<200 {
            var st = SongScopedStoreState()
            var inflightArt: [(song: String, imgs: [String])] = []
            var inflightFav: [(song: String, tok: (seq: Int, prev: Bool))] = []

            for _ in 0..<35 {
                let song = "track-\(rng.next() % 4)"
                switch rng.next() % 5 {
                case 0:
                    st.selectSong(song)
                    inflightArt.append((song, ["art-\(song)"]))
                case 1:
                    if !inflightArt.isEmpty {
                        let i = Int(rng.next() % UInt64(inflightArt.count))
                        let req = inflightArt.remove(at: i)
                        let applied = st.applyPolledSongArt(for: req.song, images: req.imgs)
                        if req.song != st.currentSongID {
                            XCTAssertFalse(applied, "过期歌曲的曲绘轮询结果跨歌污染了当前歌曲")
                        }
                    }
                case 2:
                    let tok = st.beginToggleFavorite(songID: song)
                    inflightFav.append((song, tok))
                case 3:
                    if !inflightFav.isEmpty {
                        let i = Int(rng.next() % UInt64(inflightFav.count))
                        let req = inflightFav.remove(at: i)
                        let before = st.favorites[req.song]
                        let rolled = st.rollbackToggleFavorite(songID: req.song, token: req.tok)
                        if !rolled {
                            XCTAssertEqual(st.favorites[req.song], before)
                        }
                    }
                default:
                    if let artID = st.songArtSongID {
                        XCTAssertEqual(artID, st.currentSongID, "当前展示曲绘归属与当前播放歌曲不一致")
                    }
                }
            }
        }
    }

    func testMacShellOverlayFullscreenAndTrustBoundaryInvariants() {
        var rng = SplitMix64(seed: 20261209)
        for _ in 0..<200 {
            var st = MacShellOverlayState()
            let origWindowed = st.windowedFrame
            var pendingPlays: [Int] = []
            var pendingAnims: [Int] = []

            for _ in 0..<35 {
                let trusted = (rng.next() % 3) != 0
                switch rng.next() % 6 {
                case 0:
                    if let g = st.beginCinemaPlay(trustedMainFrame: trusted) {
                        XCTAssertTrue(trusted, "非受信子 frame 竟然触发了原生放映厅")
                        pendingPlays.append(g)
                    } else {
                        XCTAssertFalse(trusted)
                    }
                case 1:
                    if !pendingPlays.isEmpty {
                        let i = Int(rng.next() % UInt64(pendingPlays.count))
                        let g = pendingPlays.remove(at: i)
                        let opened = st.finishCinemaPlayAfterCookieSync(gen: g)
                        if g != st.cinemaSessionGen {
                            XCTAssertFalse(opened, "已关闭/过期的放映厅在异步 Cookie 同步后复活")
                        }
                    }
                case 2:
                    st.closeCinema()
                    XCTAssertFalse(st.cinemaActive)
                case 3:
                    // 模拟动画中途半缩放尺寸重入
                    if st.isAnimating {
                        st.currentFrame = (50, 50, 1400, 900)
                    }
                    if let g = st.enterNotchFullscreen(screenFrame: (0, 0, 1512, 982), trustedMainFrame: trusted) {
                        XCTAssertTrue(trusted)
                        pendingAnims.append(g)
                    }
                case 4:
                    if !pendingAnims.isEmpty {
                        let i = Int(rng.next() % UInt64(pendingAnims.count))
                        st.finishFullscreenAnimation(gen: pendingAnims.remove(at: i))
                    }
                default:
                    // 不变量：全屏动画重入绝不损坏原始 windowedFrame
                    XCTAssertEqual(st.windowedFrame.x, origWindowed.x)
                    XCTAssertEqual(st.windowedFrame.y, origWindowed.y)
                    XCTAssertEqual(st.windowedFrame.w, origWindowed.w)
                    XCTAssertEqual(st.windowedFrame.h, origWindowed.h)
                    // 不变量：webViewHidden 恒等于 cinemaActive || galleryActive
                    XCTAssertEqual(st.webViewHidden, st.cinemaActive || st.galleryActive)
                }
            }
        }
    }
}
