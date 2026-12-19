import AppKit
import SwiftUI

extension Notification.Name {
    static let yinqiOpenPlaylist = Notification.Name("YinqiOpenPlaylist")
}

/// Small AppKit text prompts for destructive or naming actions.
/// macOS menus cannot host a sheet reliably, so these use the platform's native modal dialog.
@MainActor
enum MacPlaylistDialogs {
    static func playlistNamePrompt(title: String, message: String, initial: String = "", confirm: String) -> String? {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = message
        alert.addButton(withTitle: confirm)
        alert.addButton(withTitle: "取消")

        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 280, height: 24))
        field.stringValue = initial
        field.placeholderString = "歌单名称"
        alert.accessoryView = field
        alert.window.initialFirstResponder = field

        let response = alert.runModal()
        guard response == .alertFirstButtonReturn else { return nil }
        return field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func createPlaylistWithSong(_ song: Song? = nil, store: YinqiStore) {
        let message = song.map { "会把「\($0.title)」一起放进去；在线曲目入库完成后自动加入。" } ?? "先建一张空歌单，之后在任何一首歌的菜单里加入。"
        guard let name = playlistNamePrompt(title: "新建歌单", message: message, confirm: "创建") else { return }
        guard !name.isEmpty else {
            store.showToast("歌单名称不能为空")
            return
        }
        Task {
            switch await store.createPlaylistDetailed(name: name, songs: song.map { [$0] } ?? []) {
            case .created(let report):
                store.showToast(report.feedbackMessage())
                NotificationCenter.default.post(name: .yinqiOpenPlaylist, object: nil, userInfo: ["playlistID": report.playlist.id])
            case .failed(let error):
                store.showToast(error)
            }
        }
    }

    static func renamePlaylist(_ playlist: Playlist, store: YinqiStore) {
        guard let name = playlistNamePrompt(
            title: "重命名歌单",
            message: "新的名字会同步到所有设备。",
            initial: playlist.name,
            confirm: "保存"
        ) else { return }
        guard !name.isEmpty else {
            store.showToast("歌单名称不能为空")
            return
        }
        guard name != playlist.name else { return }
        Task { _ = await store.renamePlaylist(id: playlist.id, newName: name) }
    }

    static func confirmDeletePlaylist(_ playlist: Playlist, songCount: Int) -> Bool {
        let alert = NSAlert()
        alert.messageText = "删除歌单「\(playlist.name)」？"
        alert.informativeText = songCount > 0
            ? "里面的 \(songCount) 首歌仍留在曲库里，只是这张歌单会被删除。这个操作不能撤销。"
            : "这张空歌单会被删除。这个操作不能撤销。"
        alert.addButton(withTitle: "删除")
        alert.addButton(withTitle: "取消")
        alert.buttons.first?.hasDestructiveAction = true
        return alert.runModal() == .alertFirstButtonReturn
    }
}
