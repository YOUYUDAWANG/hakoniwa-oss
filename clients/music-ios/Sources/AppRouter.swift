import Foundation
import Observation
import SwiftUI

enum AppTab: String, Hashable, CaseIterable {
    case listen
    case discover
    case library
    case search

    var title: String {
        switch self {
        case .listen: "现在听"
        case .discover: "发现"
        case .library: "曲库"
        case .search: "搜索"
        }
    }

    var icon: String {
        switch self {
        case .listen: "play.circle"
        case .discover: "sparkles"
        case .library: "music.note.list"
        case .search: "magnifyingglass"
        }
    }
}

enum AppRoute: Hashable {
    case album(id: String)
    case artist(id: String)
    case onlineArtist(provider: String, id: String, name: String)
    case onlineCollection(kind: String, id: String, title: String, provider: String?)
    case playlist(id: String)
    case favorites
    case allSongs
    case albumsList
    case artistsList
    case playlistsList
    case history
    case replay
    case songArtGallery
    case ingestQueue
    case broughtSongs
    case downloads
    case settings
}

@MainActor
@Observable
final class AppRouter {
    var selectedTab: AppTab = .listen
    var listenPath: [AppRoute] = []
    var discoverPath: [AppRoute] = []
    var libraryPath: [AppRoute] = []
    var searchPath: [AppRoute] = []
    var scrollToTopToken = 0
    var showsMoodSheet = false
    private var returnToPlayerOrigin: (tab: AppTab, depth: Int)?
    private var zoomSources: [AppTab: [AppRoute: String]] = [:]

    func path(for tab: AppTab) -> [AppRoute] {
        switch tab {
        case .listen: listenPath
        case .discover: discoverPath
        case .library: libraryPath
        case .search: searchPath
        }
    }

    func setPath(_ newPath: [AppRoute], for tab: AppTab) {
        let oldCount = path(for: tab).count
        switch tab {
        case .listen: listenPath = newPath
        case .discover: discoverPath = newPath
        case .library: libraryPath = newPath
        case .search: searchPath = newPath
        }
        if newPath.isEmpty {
            zoomSources[tab] = nil
        } else if var map = zoomSources[tab] {
            let active = Set(newPath)
            map = map.filter { active.contains($0.key) }
            zoomSources[tab] = map.isEmpty ? nil : map
        }
        if let origin = returnToPlayerOrigin, origin.tab == tab, newPath.count < oldCount, newPath.count <= origin.depth {
            returnToPlayerOrigin = nil
            onReturnToPlayer?()
        }
    }

    @ObservationIgnored var onReturnToPlayer: (() -> Void)?

    func zoomSourceID(for route: AppRoute, in tab: AppTab) -> String? {
        zoomSources[tab]?[route]
    }

    func selectTab(_ tab: AppTab) {
        returnToPlayerOrigin = nil
        if tab == selectedTab {
            if !path(for: tab).isEmpty {
                setPath([], for: tab)
            } else {
                scrollToTopToken += 1
            }
        } else {
            selectedTab = tab
        }
    }

    func push(_ route: AppRoute, zoomSourceID: String? = nil) {
        if let zoomSourceID, !zoomSourceID.isEmpty {
            zoomSources[selectedTab, default: [:]][route] = zoomSourceID
        } else {
            zoomSources[selectedTab]?.removeValue(forKey: route)
        }
        var current = path(for: selectedTab)
        current.append(route)
        setPath(current, for: selectedTab)
    }

    func openFromPlayer(_ route: AppRoute) {
        returnToPlayerOrigin = (tab: selectedTab, depth: path(for: selectedTab).count)
        push(route, zoomSourceID: nil)
    }
}

// MARK: - Unified 5-Group Song Menu (UI_INTERACTION_PLAN.md 3.1)

enum SongMenuAction: Equatable, Hashable, Sendable {
    case playNext
    case appendQueue
    case playSimilar
    case toggleFavorite
    case addToPlaylist
    case momentMore
    case momentCool
    case goToAlbum(String)
    case goToOnlineAlbum(provider: String?, id: String, title: String)
    case goToArtist(String)
    case lookupArtist(String)
    case downloadOffline
    case removeOffline
    case ingestOnline
    case avoidSong
    case songInfo
}

struct SongMenuGroup: Equatable, Sendable {
    let title: String
    let actions: [SongMenuAction]
}

struct SongMenuContext: Equatable, Sendable {
    var isCurrentPlaying: Bool = false
    var hideFavoriteButton: Bool = false
    var currentAlbumID: String? = nil
    var currentArtistID: String? = nil
    var currentArtistName: String? = nil
    var isPinnedOffline: Bool = false
    var isAlreadyIngested: Bool = false
    var showAvoid: Bool = false
}

enum SongMenuSpec {
    /// Generates the fixed song menu groups (播放 / 收藏 / 听感 / 前往 / 离线 / 资料) and hides redundant entries by context.
    static func groups(for song: Song, context: SongMenuContext) -> [SongMenuGroup] {
        var result: [SongMenuGroup] = []

        if !context.isCurrentPlaying {
            result.append(SongMenuGroup(title: "播放", actions: [.playNext, .appendQueue]))
        }

        var collect: [SongMenuAction] = []
        if !context.hideFavoriteButton { collect.append(.toggleFavorite) }
        collect.append(.addToPlaylist)
        if !collect.isEmpty {
            result.append(SongMenuGroup(title: "收藏", actions: collect))
        }

        result.append(SongMenuGroup(title: "听感", actions: [.momentMore, .momentCool]))

        var nav: [SongMenuAction] = []
        if let aid = song.albumId, !aid.isEmpty, aid != context.currentAlbumID {
            nav.append(.goToAlbum(aid))
        } else if song.isOnline, let oaid = song.onlineAlbumId, !oaid.isEmpty, oaid != context.currentAlbumID {
            nav.append(.goToOnlineAlbum(provider: song.provider, id: oaid, title: song.album.isEmpty ? song.title : song.album))
        }
        let sameArtistName = context.currentArtistName.map {
            !$0.isEmpty && !song.artist.isEmpty && $0.caseInsensitiveCompare(song.artist) == .orderedSame
        } ?? false
        if !sameArtistName {
            if let arid = song.artistId, !arid.isEmpty, arid != context.currentArtistID {
                nav.append(.goToArtist(arid))
            } else if !song.artist.isEmpty, context.currentArtistID == nil {
                nav.append(.lookupArtist(song.artist))
            }
        }
        if !nav.isEmpty {
            result.append(SongMenuGroup(title: "前往", actions: nav))
        }

        if song.isOnline {
            if !song.isAlreadyInLibrary && !context.isAlreadyIngested {
                result.append(SongMenuGroup(title: "入库", actions: [.ingestOnline]))
            }
        } else {
            result.append(SongMenuGroup(
                title: "离线",
                actions: [context.isPinnedOffline ? .removeOffline : .downloadOffline]
            ))
        }

        var meta: [SongMenuAction] = [.playSimilar]
        if context.showAvoid { meta.append(.avoidSong) }
        meta.append(.songInfo)
        result.append(SongMenuGroup(title: "资料", actions: meta))

        return result
    }
}
