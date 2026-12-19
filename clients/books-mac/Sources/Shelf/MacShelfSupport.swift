import Foundation

@MainActor
extension ShuxiModel {
    /// 漫画书架独立拉取：一个来源失败不覆盖、不阻塞普通书库；同时与本机 MangaNativeStore 离线队列合流。
    @discardableResult
    func loadMangaShelf() async -> Bool {
        let cacheKey = Self.booksLibraryCacheKey + ".manga"
        if books.mangaShelf.isEmpty {
            let localStoreItems = Array(books.mangaStore.shelfById.values)
            if !localStoreItems.isEmpty {
                books.mangaShelf = localStoreItems
            } else if let cached = snapshotCache.load([MangaTitle].self, for: cacheKey) {
                books.mangaShelf = cached
            }
        }
        guard let client else {
            if books.mangaShelf.isEmpty { books.mangaError = LifeFailure.notConfigured.localizedDescription }
            return false
        }
        let epoch = authEpoch
        await books.mangaStore.flushOutbox(client: client)
        do {
            let shelf = try await client.get("api/books/manga/shelf", as: MangaShelf.self, owner: true)
            guard epoch == authEpoch else { return false }
            let synced = await books.mangaStore.syncShelf(client: client)
            let merged = synced.isEmpty ? shelf.items : synced
            books.mangaShelf = merged
            if let data = try? JSONEncoder().encode(merged) {
                snapshotCache.save(data, for: cacheKey)
            }
            books.mangaError = nil
            return true
        } catch {
            // 失败只保留上次快照；绝不把一时超时当成「漫画都被删了」。
            books.mangaError = error.localizedDescription
            return false
        }
    }

    func refreshMangaShelfFromLocalStore() {
        let items = Array(books.mangaStore.shelfById.values)
            .sorted { ($0.progress?.at ?? $0.addedAt ?? 0) > ($1.progress?.at ?? $1.addedAt ?? 0) }
        if !items.isEmpty {
            books.mangaShelf = items
            if let data = try? JSONEncoder().encode(items) {
                snapshotCache.save(data, for: Self.booksLibraryCacheKey + ".manga")
            }
        }
    }

    @discardableResult
    func importLocalFileCopy(_ url: URL, askBeforeCloudSync: Bool, openAfterImport: Bool = false) async -> LibraryBook? {
        do {
            let local = try await importBookToLocal(url)
            if openAfterImport && local.openableInReader {
                books.readerDisplayMode = .originalText
                books.activeReader = local
            }
            if askBeforeCloudSync {
                showNotice(openAfterImport
                           ? "已打开《\(local.displayTitle)》（本机副本，可在书架右键同步到箱庭）"
                           : "《\(local.displayTitle)》已存到这台 Mac，右键封面可同步到箱庭书库")
            }
            return local
        } catch {
            showNotice(error.localizedDescription)
            return nil
        }
    }
}
