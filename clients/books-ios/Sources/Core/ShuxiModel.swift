import Foundation
import Observation

enum ShuxiTab: String, CaseIterable, Hashable {
    case shelf
    case notes
    case discover

    var title: String {
        switch self {
        case .shelf: "书架"
        case .notes: "笔记"
        case .discover: "找书"
        }
    }

    var icon: String {
        switch self {
        case .shelf: "books.vertical"
        case .notes: "highlighter"
        case .discover: "magnifyingglass"
        }
    }
}

/// 全局默认阅读偏好（用于设置页与未单独配置过的新书初始化；不改动 `BookPrefs()` 自身默认构造以保单测与同步契约）。
enum ShuxiReadingDefaults {
    private static let themeKey = "shuxi.defaults.theme"
    private static let fontKey = "shuxi.defaults.font"
    private static let flowKey = "shuxi.defaults.flow"
    private static let keepAwakeKey = "shuxi.defaults.keepAwake"
    private static let spoilerKey = "shuxi.defaults.spoilerMode"

    static var theme: BookPrefs.Theme {
        get {
            UserDefaults.standard.string(forKey: themeKey).flatMap(BookPrefs.Theme.init(rawValue:)) ?? .auto
        }
        set {
            UserDefaults.standard.set(newValue.rawValue, forKey: themeKey)
        }
    }

    static var font: Int {
        get {
            let v = UserDefaults.standard.integer(forKey: fontKey)
            return v == 0 ? 100 : min(max(v, BookPrefs.fontRange.lowerBound), BookPrefs.fontRange.upperBound)
        }
        set {
            let clamped = min(max(newValue, BookPrefs.fontRange.lowerBound), BookPrefs.fontRange.upperBound)
            UserDefaults.standard.set(clamped, forKey: fontKey)
        }
    }

    static var flow: BookPrefs.Flow {
        get {
            UserDefaults.standard.string(forKey: flowKey).flatMap(BookPrefs.Flow.init(rawValue:)) ?? .paginated
        }
        set {
            UserDefaults.standard.set(newValue.rawValue, forKey: flowKey)
        }
    }

    static var keepAwake: Bool {
        get { UserDefaults.standard.bool(forKey: keepAwakeKey) }
        set { UserDefaults.standard.set(newValue, forKey: keepAwakeKey) }
    }

    static var spoilerMode: String {
        get {
            let raw = UserDefaults.standard.string(forKey: spoilerKey) ?? "protect"
            return ["protect", "reread_open", "unlocked"].contains(raw) ? raw : "protect"
        }
        set {
            let clean = ["protect", "reread_open", "unlocked"].contains(newValue) ? newValue : "protect"
            UserDefaults.standard.set(clean, forKey: spoilerKey)
        }
    }

    static var hasUserConfigured: Bool {
        UserDefaults.standard.object(forKey: themeKey) != nil
            || UserDefaults.standard.object(forKey: fontKey) != nil
            || UserDefaults.standard.object(forKey: flowKey) != nil
            || UserDefaults.standard.object(forKey: keepAwakeKey) != nil
    }

    static func applyToNewBook(_ prefs: inout BookPrefs) {
        if UserDefaults.standard.object(forKey: themeKey) != nil { prefs.theme = theme }
        if UserDefaults.standard.object(forKey: fontKey) != nil { prefs.font = font }
        if UserDefaults.standard.object(forKey: flowKey) != nil { prefs.flow = flow }
        if UserDefaults.standard.object(forKey: keepAwakeKey) != nil { prefs.keepAwake = keepAwake }
    }
}

@Observable
@MainActor
final class ShuxiModel {
    static let liveShared = ShuxiModel(loadAccount: true)
    static let defaultServer = "https://hakoniwa.example.com"

    private static let serverDefaultsKey = "shuxi.server"
    private static let sessionAccount = "shuxi_session"
    private static let keyAccount = "shuxi_api_key"

    var selectedTab: ShuxiTab = .shelf
    var isNowPlayingPresented: Bool {
        if case .listening = books.presentation { return true }
        return false
    }
    var signingIn = false
    var error: String?
    var noticeMessage: String?
    var owner = false
    /// 当任一受保护接口返回 HTTP 401 时置真；保留离线可读能力，同时在界面明示登录已过期并引导重登。
    var authExpired = false
    /// 界面一键触发重新登录弹窗（跨书架、侧栏与阅读器共用）。
    var reAuthRequested = false

    var client: LifeClient?
    var authEpoch = 0
    let books: BooksStore
    var snapshotCache: LocalSnapshotCache
    var configuredServer: String
    /// Mac 端当前本机存储作用域（服务器 + 服务端身份的散列）；iOS 保持原单账号路径。
    var credentialScope = ""
    var accountName = ""

    @ObservationIgnored private var noticeTask: Task<Void, Never>?

    var hasCredential: Bool {
        guard let c = client else { return false }
        return owner || c.sessionToken != nil || !c.key.isEmpty
    }

    var canEnterApp: Bool {
        hasCredential || !books.library.isEmpty
    }


    private func credentialAccount(_ base: String) -> String {
        #if os(macOS)
        return ShuxiAccountStorage.keychainAccount(base, scope: credentialScope)
        #else
        return base
        #endif
    }

    private func keychainSecret(_ base: String) -> String? {
        #if os(macOS)
        if !credentialScope.isEmpty, let scoped = Keychain.get(credentialAccount(base)) {
            return scoped
        }
        // 只有还没识别任何账号时才读开发期未分 scope 的兜底条目；已有 scope 绝不猜它属于谁。
        return credentialScope.isEmpty ? Keychain.get(base) : nil
        #else
        return Keychain.get(base)
        #endif
    }

    private func storeCredential(_ value: String, for base: String) {
        Keychain.set(value, for: credentialAccount(base))
    }

    /// Mac 登录成功后先知道服务端身份，再把本机存储与钥匙串切到该账号自己的命名空间。
    /// 这一步必须在恢复书架前完成，否则离线队列、快照和书文件会跨账号串用。
    private func activateMacAccount(_ me: Me) {
        #if os(macOS)
        let scope = ShuxiAccountStorage.scope(server: configuredServer, accountName: me.name)
        let changed = scope != credentialScope
        credentialScope = scope
        accountName = me.name
        if changed || signingIn {
            let credentials = [(Self.sessionAccount, client?.sessionToken), (Self.keyAccount, client?.key)]
            let saved = credentials.allSatisfy { base, value in
                guard let value, !value.isEmpty else { return true }
                return Keychain.set(value, for: credentialAccount(base))
            }
            if saved {
                ShuxiAccountStorage.save(scope: scope, accountName: me.name)
                // Do not delete an unreadable legacy record during automatic migration.
                // The saved scope excludes unscoped credentials until explicit logout.
                if signingIn {
                    for (base, value) in credentials where value?.isEmpty != false {
                        Keychain.set("", for: credentialAccount(base))
                    }
                }
            } else {
                self.error = "未能保存登录状态，下次打开可能需要重新登录"
            }
        }
        if changed {
            snapshotCache = ShuxiAccountStorage.makeSnapshotCache(scope: scope)
            let scopedFonts = ShuxiAccountStorage.makeCustomFontStore(scope: scope)
            let scopedDict = ShuxiAccountStorage.makeOfflineDictionary(scope: scope)
            BookCustomFontStore.setActive(scopedFonts)
            BookOfflineDictionary.setActive(scopedDict)
            BookOfflineDictionaryManager.shared.switchDictionary(scopedDict)
            books.resetForAccount(
                local: ShuxiAccountStorage.makeLocalStore(scope: scope),
                outbox: ShuxiAccountStorage.makeOutboxStore(scope: scope),
                mangaStore: ShuxiAccountStorage.makeMangaStore(scope: scope),
                fonts: scopedFonts,
                dictionary: scopedDict
            )
        }
        #endif
    }

    var bundledAPIKey: String {
        (Bundle.main.infoDictionary?["HibiAPIKey"] as? String ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    // 只有正式应用入口恢复登录。预览和测试模型不读取设备账号或发出真实请求。
    init(books: BooksStore? = nil, snapshotCache: LocalSnapshotCache = .shared, loadAccount: Bool = false) {
        self.snapshotCache = snapshotCache
        self.books = books ?? BooksStore()
        guard loadAccount else {
            self.configuredServer = Self.defaultServer
            return
        }
        let info = Bundle.main.infoDictionary
        let bundledServer = (info?["HibiServer"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let savedServer = UserDefaults.standard.string(forKey: Self.serverDefaultsKey)?.trimmingCharacters(in: .whitespacesAndNewlines)
        let server = [savedServer, bundledServer].compactMap { $0 }.first { !$0.isEmpty } ?? Self.defaultServer
        self.configuredServer = server

        #if os(macOS)
        credentialScope = ShuxiAccountStorage.savedScope
        accountName = ShuxiAccountStorage.savedAccountName
        if !credentialScope.isEmpty {
            self.snapshotCache = ShuxiAccountStorage.makeSnapshotCache(scope: credentialScope)
            let scopedFonts = ShuxiAccountStorage.makeCustomFontStore(scope: credentialScope)
            let scopedDict = ShuxiAccountStorage.makeOfflineDictionary(scope: credentialScope)
            BookCustomFontStore.setActive(scopedFonts)
            BookOfflineDictionary.setActive(scopedDict)
            BookOfflineDictionaryManager.shared.switchDictionary(scopedDict)
            self.books.resetForAccount(
                local: ShuxiAccountStorage.makeLocalStore(scope: credentialScope),
                outbox: ShuxiAccountStorage.makeOutboxStore(scope: credentialScope),
                mangaStore: ShuxiAccountStorage.makeMangaStore(scope: credentialScope),
                fonts: scopedFonts,
                dictionary: scopedDict
            )
        }
        #endif
        let keyFromChain = keychainSecret(Self.keyAccount) ?? ""
        let keyFromPlist = (info?["HibiAPIKey"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let apiKey = keyFromChain.isEmpty ? keyFromPlist : keyFromChain
        if keyFromChain.isEmpty && !keyFromPlist.isEmpty {
            storeCredential(keyFromPlist, for: Self.keyAccount)
        }
        let session = keychainSecret(Self.sessionAccount)
        self.client = try? LifeClient(server: server, key: apiKey, sessionToken: session)
        if session != nil || !apiKey.isEmpty {
            self.owner = true
        }
    }

    func configure(server: String, key: String = "", sessionToken: String? = nil, persistCredentials: Bool = true) {
        let cleanServer = server.trimmingCharacters(in: .whitespacesAndNewlines)
        configuredServer = cleanServer.isEmpty ? Self.defaultServer : cleanServer
        UserDefaults.standard.set(configuredServer, forKey: Self.serverDefaultsKey)
        if persistCredentials, !key.isEmpty { storeCredential(key, for: Self.keyAccount) }
        if persistCredentials, let sessionToken { storeCredential(sessionToken, for: Self.sessionAccount) }
        let finalKey = key.isEmpty ? (keychainSecret(Self.keyAccount) ?? "") : key
        let finalSession = sessionToken ?? keychainSecret(Self.sessionAccount)
        books.clearSearch()
        authEpoch &+= 1
        client = try? LifeClient(server: configuredServer, key: finalKey, sessionToken: finalSession)
        owner = finalSession != nil || !finalKey.isEmpty
        authExpired = false
    }

    static func isUnauthorizedError(_ error: Error) -> Bool {
        if case let LifeFailure.http(code, _) = error, code == 401 { return true }
        if case let BookLocalError.http(code) = error, code == 401 { return true }
        return false
    }

    func handleAuthErrorIfNeeded(_ error: Error) {
        if Self.isUnauthorizedError(error) {
            authExpired = true
        }
    }

    func requestReAuthentication() {
        reAuthRequested = true
    }

    func showNotice(_ text: String) {
        noticeMessage = text
        noticeTask?.cancel()
        noticeTask = Task { @MainActor [weak self] in
            try? await Task.sleep(for: .seconds(2.8))
            guard !Task.isCancelled else { return }
            self?.noticeMessage = nil
        }
    }

    func launchSession() async {
        guard let client else { return }
        let epoch = authEpoch
        do {
            let me = try await client.get("api/me", as: Me.self, owner: true)
            guard epoch == authEpoch else { return }
            authExpired = false
            reAuthRequested = false
            owner = me.isOwner || client.sessionToken != nil || !client.key.isEmpty
            activateMacAccount(me)
        } catch {
            guard epoch == authEpoch else { return }
            handleAuthErrorIfNeeded(error)
        }
        #if os(macOS)
        async let libraryLoad: Void = loadBooks()
        async let mangaLoad: Bool = loadMangaShelf()
        async let voicesLoad: Void = fetchTTSVoices()
        _ = await libraryLoad
        _ = await mangaLoad
        _ = await voicesLoad
        #else
        await loadBooks()
        await fetchTTSVoices()
        #endif
    }

    func signInWithPasskey() async {
        guard !signingIn else { return }
        if client == nil { configure(server: configuredServer) }
        guard let client else {
            error = LifeFailure.notConfigured.localizedDescription
            return
        }
        signingIn = true
        error = nil
        defer { signingIn = false }
        do {
            #if os(macOS)
            // 通行密钥登录本身不需要旧凭据；用干净客户端，避免换账号时把旧 key 写进新账号命名空间。
            let authClient = try LifeClient(server: configuredServer, key: "", sessionToken: nil)
            let opt = try await authClient.loginOptions()
            let credential = try await PasskeyLogin.assert(relyingParty: authClient.relyingParty, challenge: opt.challenge)
            try await authClient.login(challengeID: opt.id, credential: credential)
            self.client = authClient
            #else
            let opt = try await client.loginOptions()
            let credential = try await PasskeyLogin.assert(relyingParty: client.relyingParty, challenge: opt.challenge)
            try await client.login(challengeID: opt.id, credential: credential)
            #endif
            #if os(iOS)
            if let token = client.sessionToken {
                storeCredential(token, for: Self.sessionAccount)
            }
            #endif
            owner = true
            authExpired = false
            reAuthRequested = false
            HibiHaptics.success()
            await launchSession()
        } catch {
            let ns = error as NSError
            if ns.code != 1001 { // 非用户主动取消
                if let desc = (error as? LocalizedError)?.errorDescription, !desc.isEmpty {
                    self.error = desc
                } else if ns.domain == "com.apple.AuthenticationServices.AuthorizationError", ns.code == 1004 {
                    self.error = "通行密钥验证未通过（系统关联域名校验未就绪或暂无可用通行密钥，请稍候重开书箱再试）"
                } else {
                    self.error = "通行密钥登录失败（\(ns.domain) \(ns.code)），请重试"
                }
            }
        }
    }

    func signInWithAPIKey(server: String, apiKey: String) async {
        guard !signingIn else { return }
        let cleanKey = apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleanKey.isEmpty else {
            error = "请填写箱庭访问密钥"
            return
        }
        signingIn = true
        error = nil
        defer { signingIn = false }
        #if os(macOS)
        configure(server: server, persistCredentials: false)
        authEpoch &+= 1
        client = try? LifeClient(server: configuredServer, key: cleanKey, sessionToken: nil)
        #else
        configure(server: server, key: cleanKey, sessionToken: nil)
        #endif
        guard let client else {
            error = LifeFailure.notConfigured.localizedDescription
            return
        }
        do {
            let me = try await client.get("api/me", as: Me.self, owner: true)
            guard me.canUseBooks else {
                owner = false
                error = "这把密钥缺少书箱需要的 read/write/sealed 权限"
                return
            }
            owner = true
            authExpired = false
            reAuthRequested = false
            HibiHaptics.success()
            await launchSession()
        } catch {
            owner = false
            handleAuthErrorIfNeeded(error)
            self.error = (error as? LocalizedError)?.errorDescription ?? error.localizedDescription
        }
    }

    func signOut() {
        authEpoch &+= 1
        #if os(macOS)
        // 只撤凭据和内存态；账号目录里的书、快照和待同步队列保留，重新登录同一账号时原样接回。
        storeCredential("", for: Self.sessionAccount)
        storeCredential("", for: Self.keyAccount)
        Keychain.set("", for: Self.sessionAccount)
        Keychain.set("", for: Self.keyAccount)
        credentialScope = ""
        accountName = ""
        ShuxiAccountStorage.clearSavedSessionPointer()
        snapshotCache = ShuxiAccountStorage.makeSnapshotCache(scope: "")
        let signedOutFonts = ShuxiAccountStorage.makeCustomFontStore(scope: "")
        let signedOutDict = ShuxiAccountStorage.makeOfflineDictionary(scope: "")
        BookCustomFontStore.setActive(signedOutFonts)
        BookOfflineDictionary.setActive(signedOutDict)
        BookOfflineDictionaryManager.shared.switchDictionary(signedOutDict)
        books.resetForAccount(
            local: ShuxiAccountStorage.makeLocalStore(scope: ""),
            outbox: ShuxiAccountStorage.makeOutboxStore(scope: ""),
            mangaStore: ShuxiAccountStorage.makeMangaStore(scope: ""),
            fonts: signedOutFonts,
            dictionary: signedOutDict
        )
        #else
        Keychain.set("", for: Self.sessionAccount)
        Keychain.set("", for: Self.keyAccount)
        snapshotCache.clearAll()
        books.ttsPlayer.stop()
        books.activeReader = nil
        books.library = []
        #endif
        client = try? LifeClient(server: configuredServer, key: "", sessionToken: nil)
        owner = false
        authExpired = false
        reAuthRequested = false
        books.readerDisplayMode = .originalText
        books.clearSearch()
    }

    /// 统一展开全屏台本舞台：若阅读器正开着同本书，原地切到台本模式，避免重开模态。
    func presentDramaStage() {
        guard books.ttsPlayer.isActive else { return }
        if let activeReader = books.activeReader,
           activeReader.id == books.ttsPlayer.activeBook?.id {
            books.readerDisplayMode = .dramaTranscript
        } else {
            books.presentation = .listening
        }
    }

    func openReaderFromNowPlaying(_ book: LibraryBook) {
        books.readerDisplayMode = .originalText
        books.presentation = .reading(book, followPlayback: true)
    }

    func handleDeepLink(_ url: URL) {
        guard url.scheme == ShuxiAppGroup.urlScheme else { return }
        let host = (url.host ?? "").lowercased()
        let pathParts = url.pathComponents.filter { $0 != "/" }
        let queryItems = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
        let queryCFI = queryItems.first(where: { $0.name == "cfi" })?.value
        if host == "nowplaying" {
            presentDramaStage()
            return
        }
        if host == "shelf" {
            selectedTab = .shelf
            books.activeReader = nil
            return
        }
        if host == "manga", let idStr = pathParts.first, let mid = Int(idStr), mid > 0 {
            selectedTab = .shelf
            let title = books.mangaStore.shelfById[mid]?.title
                ?? books.mangaShelf.first(where: { $0.id == mid })?.title
                ?? "漫画"
            var row = LibraryBook(id: -mid, title: title, authors: "漫画", fileExtension: "manga", readable: false)
            row.coverUrl = "/api/books/manga/\(mid)/cover"
            books.activeReader = row
            return
        }
        if host == "books" || host == "listen" {
            selectedTab = .shelf
            if let idStr = pathParts.first, let bid = Int(idStr), bid > 0 {
                if host == "listen" {
                    if let book = books.library.first(where: { $0.id == bid }) {
                        #if os(iOS)
                        Task { await startHeadlessListening(book: book) }
                        #else
                        books.activeReader = book
                        Task {
                            let ch = localBookReading(book).state.currentChapterIndex
                                ?? BookReadingState.epubSpineIndex(fromCFI: book.reading.cfi)
                                ?? 0
                            _ = await books.ttsPlayer.start(book: book, chapterIndex: ch, life: self)
                        }
                        #endif
                    } else {
                        books.pendingListenBookID = bid
                        Task { await loadBooks() }
                    }
                    return
                }
                openBook(id: bid, jumpToCFI: queryCFI)
                return
            }
            if host == "books" {
                books.activeReader = nil
                return
            }
        }
    }
}
