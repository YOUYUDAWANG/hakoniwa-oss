import Foundation
import Libmpv

/// One speculative stream, never a second playback session. The regular /play
/// request still decides visibility, selected version and resume position.
@MainActor
final class CinemaWarmup {
    static let shared = CinemaWarmup()
    private var task: Task<Void, Never>?
    private var candidate: CinemaReader?
    private var key: String?
    private var sessionID: UUID?
    private var posterID: String?

    func cancelUnlessMatching(_ id: String) {
        if key != id && posterID != id { cancel() }
    }

    func cancel() {
        task?.cancel()
        task = nil
        key = nil
        sessionID = nil
        posterID = nil
        candidate?.cancel()
        candidate = nil
    }

    func prepare(_ id: String, client: CinemaClient, fromPoster: Bool = false, series: Bool = false) {
        guard !id.isEmpty, (key != id && posterID != id) || sessionID != client.sessionID else { return }
        cancel()
        key = id
        posterID = fromPoster ? id : nil
        let session = client.sessionID
        sessionID = session
        task = Task {
            do {
                if !fromPoster { try await Task.sleep(for: .milliseconds(350)) }
                var target = id
                if series {
                    guard let escaped = id.addingPercentEncoding(withAllowedCharacters: .alphanumerics) else { return }
                    let detail = try await client.get("api/cinema/item/\(escaped)", as: CinemaItemDetail.self)
                    try Task.checkCancellation()
                    guard let episode = detail.next?.id ?? detail.episodes.first?.id else { cancel(); return }
                    target = episode
                    key = episode
                }
                guard let escaped = target.addingPercentEncoding(withAllowedCharacters: .alphanumerics) else { return }
                let info = try await client.get("api/cinema/play/\(escaped)", as: CinemaPlayInfo.self)
                try Task.checkCancellation()
                guard session == client.sessionID, let value = info.external,
                      let url = URL(string: value), url.scheme == "https" else { cancel(); return }
                if fromPoster {
                    guard let hash = CinemaDiskCache.key(for: url) else { cancel(); return }
                    let miss = await CinemaDiskCache.shared.missingHeader(hash)
                    try Task.checkCancellation()
                    guard miss, session == client.sessionID else { cancel(); return }
                }
                let reader = CinemaReader(url: url)
                candidate = reader
                reader.prepare(resume: info.start)
                try await Task.sleep(for: .seconds(120))
                cancel()
            } catch {
                if !Task.isCancelled { cancel() }
            }
        }
    }

    /// Start the first range as soon as /play returns. The same instance is
    /// handed to libmpv after Metal and the playback window are ready.
    func startForeground(_ value: String, resume: Double) {
        guard let url = URL(string: value), url.scheme == "https" else { cancel(); return }
        let reader = consume(url)
        candidate = reader
        reader.prepare(resume: resume, background: false)
    }

    func consume(_ url: URL) -> CinemaReader {
        defer { cancel() }
        if let reader = candidate, reader.claim(url) {
            candidate = nil
            return reader
        }
        return CinemaReader(url: url)
    }
}

final class CinemaStream {
    static let agent = CinemaReader.agent
    private let lock = NSLock()
    private var pending: (String, CinemaReader)?
    private var enabled = false
    private(set) var current: CinemaReader?

    func register(_ handle: OpaquePointer) {
        enabled = mpv_stream_cb_add_ro(handle, "hkcinema", Unmanaged.passUnretained(self).toOpaque()) { ptr, path, info in
            guard let ptr, let path, let info else { return -1 }
            let owner = Unmanaged<CinemaStream>.fromOpaque(ptr).takeUnretainedValue()
            guard let reader = owner.take(String(cString: path)) else { return -1 }
            info.pointee.cookie = Unmanaged.passRetained(reader).toOpaque()
            info.pointee.read_fn = { cookie, dst, size in
                guard let cookie, let dst else { return -1 }
                return CinemaReader.get(cookie).read(dst, size)
            }
            info.pointee.size_fn = { CinemaReader.get($0!).size() }
            info.pointee.seek_fn = { CinemaReader.get($0!).seek($1) }
            info.pointee.cancel_fn = { CinemaReader.get($0!).cancel() }
            info.pointee.close_fn = {
                let ref = Unmanaged<CinemaReader>.fromOpaque($0!)
                ref.takeRetainedValue().cancel()
            }
            return 0
        } == 0
    }

    private func take(_ key: String) -> CinemaReader? {
        lock.lock(); defer { lock.unlock() }
        guard pending?.0 == key else { return nil }
        defer { pending = nil }
        return pending?.1
    }

    @MainActor
    func path(_ original: String, direct: Bool = false) -> String {
        lock.lock(); defer { lock.unlock() }
        current?.cancel()
        pending = nil
        current = nil
        guard enabled, !direct, let url = URL(string: original), url.scheme == "https" else {
            CinemaWarmup.shared.cancel()
            return original
        }
        let key = "hkcinema://" + UUID().uuidString
        let reader = CinemaWarmup.shared.consume(url)
        current = reader
        pending = (key, reader)
        return key
    }

    deinit { current?.cancel() }
}
