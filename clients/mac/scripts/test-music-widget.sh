#!/usr/bin/env bash
# 箱庭 macOS 音乐原生组件（WidgetKit + ControlWidget）快速自检：
# 1. 校对 shim.js 语法；
# 2. 编译并运行 Shared/MusicWidgetShared.swift 状态桥接、乐观播控、指令去重与进度估算断言。
set -euo pipefail

DIR="$(cd "$(dirname "$0")/.." && pwd)"
node --check "$DIR/Resources/shim.js"

TMP_BIN="$(mktemp -t hk-music-widget-test)"
TMP_MAIN="$(mktemp -t hk-music-widget-main).swift"
trap 'rm -f "$TMP_BIN" "$TMP_MAIN"' EXIT

cat > "$TMP_MAIN" <<'SWIFT'
import Foundation

@main
struct MusicWidgetUnitTestMain {
    static func main() {
        let tmp = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("hk-music-widget-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: tmp) }
        let store = MusicWidgetStore { tmp }

        precondition(store.loadSnapshot() == .idle, "空容器应返回 idle")

        let now = Date()
        let snap = MusicWidgetSnapshot(
            title: "星座になれたら",
            artist: "結束バンド",
            album: "結束バンド",
            lyricLine: "君と集まって星座になれたら",
            isPlaying: true,
            hasSong: true,
            canPrevious: true,
            canNext: true,
            currentTime: 60,
            duration: 240,
            coverKey: "al-1",
            coverFilename: "music_cover.jpg",
            appRunning: true,
            updatedAt: now.addingTimeInterval(-10)
        )
        precondition(store.saveSnapshot(snap), "保存快照应成功")
        let loaded = store.loadSnapshot()
        precondition(loaded.title == "星座になれたら" && loaded.effectivePlaying, "读取快照应还原播放态")
        precondition(abs(loaded.estimatedCurrentTime(at: now) - 70) < 0.05, "播放中进度估算应精准累加")
        precondition(loaded.liveTimerInterval(at: now) != nil, "播放中应生成原生 timerInterval")

        store.postCommand(.toggle, notify: false)
        let afterToggle = store.loadSnapshot()
        precondition(!afterToggle.isPlaying && !afterToggle.effectivePlaying, "toggle 应立即乐观切换为暂停")
        precondition(store.consumePendingCommand()?.action == .toggle, "应消费到 toggle 指令")
        precondition(store.consumePendingCommand() == nil, "同一指令不得重复消费")

        var stopped = snap
        stopped.appRunning = false
        precondition(!stopped.effectivePlaying && stopped.liveTimerInterval(at: now) == nil, "主程序未运行时不得继续走进度条")

        print("PASS: macOS music widget store & state tests")
    }
}
SWIFT

swiftc -parse-as-library -target arm64-apple-macos14.0 \
    "$DIR/Shared/MusicWidgetShared.swift" \
    "$TMP_MAIN" \
    -o "$TMP_BIN"

"$TMP_BIN"
