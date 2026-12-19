import Foundation

// MARK: - 1. iOS HakoniwaModel 鉴权代次与聊天停流状态核

public struct ChatAuthTurnState: Equatable, Sendable {
    public var authEpoch: Int = 0
    public var isOwner: Bool = false
    public var refreshGen: Int = 0
    public var activeStreamToken: UUID? = nil
    public var running: Bool = false
    public var liveThreadID: Int? = nil
    public var hasPrivateData: Bool = false

    public init() {}

    public mutating func beginRefresh() -> (authEpoch: Int, gen: Int) {
        refreshGen += 1
        return (authEpoch, refreshGen)
    }

    public mutating func finishRefresh(token: (authEpoch: Int, gen: Int), owner: Bool, privateData: Bool) -> Bool {
        // 仅允许最新 authEpoch 且最新 gen 回写，杜绝登出后回写或登录前未登录请求覆写登录态
        guard token.authEpoch == authEpoch, token.gen == refreshGen else { return false }
        isOwner = owner
        hasPrivateData = owner && privateData
        return true
    }

    public mutating func loginWithPasskey() -> (authEpoch: Int, gen: Int) {
        // 根治 Bug 1：登录必须推进 authEpoch 并强制发起新 refresh，不被旧未登录 loading 吞掉
        authEpoch += 1
        isOwner = true
        return beginRefresh()
    }

    public mutating func logout() {
        authEpoch += 1
        refreshGen += 1
        isOwner = false
        hasPrivateData = false
        activeStreamToken = nil
        running = false
        liveThreadID = nil
    }

    public mutating func startTurn(threadID: Int) -> UUID {
        let tok = UUID()
        activeStreamToken = tok
        running = true
        liveThreadID = threadID
        return tok
    }

    public mutating func finishStopTurn(for token: UUID) -> Bool {
        // 根治 Bug 2：stopTurn 异步收尾必须校验 activeStreamToken，绝不误杀后续新会话的流
        guard activeStreamToken == token else { return false }
        activeStreamToken = nil
        running = false
        liveThreadID = nil
        return true
    }
}

// MARK: - 2. 音栖 MusicPlayer 含重复曲目队列 & Shuffle/Repeat 纯状态核

public struct QueueItem: Equatable, Sendable {
    public let entryID: UUID
    public let songID: String
    public init(entryID: UUID = UUID(), songID: String) {
        self.entryID = entryID
        self.songID = songID
    }
}

public enum RepeatMode: Equatable, Sendable {
    case off, one, all
}

public struct MusicQueueState: Equatable, Sendable {
    public private(set) var songs: [QueueItem] = []
    public private(set) var index: Int = 0
    public private(set) var shuffleEnabled: Bool = false
    public private(set) var unshuffledSongs: [QueueItem] = []
    public var repeatMode: RepeatMode = .off

    public init() {}

    public var current: QueueItem? {
        songs.indices.contains(index) ? songs[index] : nil
    }

    public var shouldAutoMixOutro: Bool {
        // 根治 Bug 10：单曲 .all 循环绝不触发跨曲 2.8s 提前淡出硬切
        guard songs.count > 1 else { return false }
        return index + 1 < songs.count || repeatMode == .all
    }

    public mutating func replaceQueue(_ items: [QueueItem], startIndex: Int = 0) {
        songs = items
        index = items.isEmpty ? 0 : max(0, min(startIndex, items.count - 1))
        shuffleEnabled = false
        unshuffledSongs = []
    }

    public mutating func toggleShuffle(using rng: inout SplitMix64) {
        guard !songs.isEmpty else { return }
        if !shuffleEnabled {
            unshuffledSongs = songs
            let cur = songs[index]
            var rest = songs
            rest.remove(at: index)
            // Fisher-Yates
            if rest.count > 1 {
                for i in stride(from: rest.count - 1, through: 1, by: -1) {
                    let j = Int(rng.next() % UInt64(i + 1))
                    if i != j { rest.swapAt(i, j) }
                }
            }
            songs = [cur] + rest
            index = 0
            shuffleEnabled = true
        } else {
            let curEntry = current?.entryID
            songs = unshuffledSongs
            unshuffledSongs = []
            shuffleEnabled = false
            if let eid = curEntry, let idx = songs.firstIndex(where: { $0.entryID == eid }) {
                index = idx
            } else {
                index = 0
            }
        }
    }

    public mutating func clearUpcomingQueue() {
        guard !songs.isEmpty else { return }
        let kept = Array(songs.prefix(index + 1))
        songs = kept
        if shuffleEnabled {
            // 根治 Bug 10：按 entryID 而非 songID 过滤，避免含重复曲目时取消 shuffle 复活已删条目
            let keptEntryIDs = Set(kept.map(\.entryID))
            unshuffledSongs.removeAll { !keptEntryIDs.contains($0.entryID) }
        }
    }

    public mutating func removeItem(at idx: Int) {
        guard songs.indices.contains(idx) else { return }
        let removed = songs.remove(at: idx)
        if shuffleEnabled {
            unshuffledSongs.removeAll { $0.entryID == removed.entryID }
        }
        if songs.isEmpty {
            index = 0
            shuffleEnabled = false
            unshuffledSongs = []
        } else if idx < index {
            index -= 1
        } else if index >= songs.count {
            index = songs.count - 1
        }
    }
}

// MARK: - 3. 音栖 YinqiStore 歌曲作用域异步资源 & 乐观操作版本号核

public struct SongScopedStoreState: Equatable, Sendable {
    public var currentSongID: String? = nil
    public var songArtSongID: String? = nil
    public var songArtImages: [String] = []
    public var favorites: [String: Bool] = [:]
    private var opSeq: [String: Int] = [:]

    public init() {}

    public mutating func selectSong(_ songID: String) {
        currentSongID = songID
        songArtSongID = nil
        songArtImages = []
    }

    public mutating func applyPolledSongArt(for targetID: String, images: [String]) -> Bool {
        // 根治 Bug 3：await 返回后必须再次校验 currentSongID == targetID，绝不跨歌污染
        guard currentSongID == targetID else { return false }
        songArtSongID = targetID
        songArtImages = images
        return true
    }

    public mutating func beginToggleFavorite(songID: String) -> (seq: Int, prev: Bool) {
        let prev = favorites[songID] ?? false
        let nextSeq = (opSeq[songID] ?? 0) + 1
        opSeq[songID] = nextSeq
        favorites[songID] = !prev
        return (nextSeq, prev)
    }

    public mutating func rollbackToggleFavorite(songID: String, token: (seq: Int, prev: Bool)) -> Bool {
        // 根治 Bug 9：只有最新序号失败才回滚，早先失败绝不覆写后续用户连点
        guard opSeq[songID] == token.seq else { return false }
        favorites[songID] = token.prev
        return true
    }
}

// MARK: - 4. macOS ShellWindowController 叠层显隐、全屏重入与信任边界核

public struct MacShellOverlayState: Equatable, Sendable {
    public var cinemaSessionGen: Int = 0
    public var cinemaActive: Bool = false
    public var galleryActive: Bool = false
    public var notchFull: Bool = false
    public var animatingGen: Int = 0
    public var isAnimating: Bool = false
    public var windowedFrame: (x: Int, y: Int, w: Int, h: Int) = (100, 100, 1280, 800)
    public var currentFrame: (x: Int, y: Int, w: Int, h: Int) = (100, 100, 1280, 800)

    public init() {}

    public static func == (lhs: Self, rhs: Self) -> Bool {
        lhs.cinemaSessionGen == rhs.cinemaSessionGen
            && lhs.cinemaActive == rhs.cinemaActive
            && lhs.galleryActive == rhs.galleryActive
            && lhs.notchFull == rhs.notchFull
            && lhs.animatingGen == rhs.animatingGen
            && lhs.isAnimating == rhs.isAnimating
            && lhs.windowedFrame == rhs.windowedFrame
            && lhs.currentFrame == rhs.currentFrame
    }

    public var webViewHidden: Bool {
        cinemaActive || galleryActive
    }

    public mutating func beginCinemaPlay(trustedMainFrame: Bool) -> Int? {
        // 根治 Bug 6：拒绝非受信子 frame 操控原生播放器
        guard trustedMainFrame else { return nil }
        cinemaSessionGen += 1
        return cinemaSessionGen
    }

    public mutating func finishCinemaPlayAfterCookieSync(gen: Int) -> Bool {
        // 根治 Bug 4：若同步 Cookie 期间已关闭或切集，绝不复活旧播放器并隐藏 webView
        guard gen == cinemaSessionGen else { return false }
        cinemaActive = true
        return true
    }

    public mutating func closeCinema() {
        cinemaSessionGen += 1
        cinemaActive = false
    }

    public mutating func enterNotchFullscreen(screenFrame: (Int, Int, Int, Int), trustedMainFrame: Bool) -> Int? {
        guard trustedMainFrame else { return nil }
        // 根治 Bug 5：动画中重入不得用半缩放 currentFrame 覆盖 windowedFrame
        if !notchFull && !isAnimating {
            windowedFrame = currentFrame
        }
        animatingGen += 1
        isAnimating = true
        notchFull = true
        currentFrame = screenFrame
        return animatingGen
    }

    public mutating func finishFullscreenAnimation(gen: Int) {
        guard gen == animatingGen else { return }
        isAnimating = false
    }
}

public struct SplitMix64: Sendable {
    private var state: UInt64
    public init(seed: UInt64) { self.state = seed }
    public mutating func next() -> UInt64 {
        state &+= 0x9e3779b97f4a7c15
        var z = state
        z = (z ^ (z >> 30)) &* 0xbf58476d1ce4e5b9
        z = (z ^ (z >> 27)) &* 0x94d049bb133111eb
        return z ^ (z >> 31)
    }
}
