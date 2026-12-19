// swiftc -D READER_CHECK Sources/Player/Cinema{Reader,DiskCache,SeekIndex}.swift scripts/check-reader.swift -o /tmp/check-reader
// python3 scripts/check-reader.py /tmp/check-reader
import Foundation

@main
enum ReaderChecks {
    static func checkDisk() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let cache = CinemaDiskCache(root: root, limit: 12)
        let key = CinemaDiskCache.key(for: URL(string: "https://example.invalid/video?pickcode=fixture")!)!
        precondition(!key.contains("fixture"))
        precondition(CinemaDiskCache.key(for: URL(string: "https://example.invalid/live")!) == nil)
        func expect(_ store: CinemaDiskCache, _ pos: Int64, _ expected: [UInt8]?) {
            let done = DispatchSemaphore(value: 0)
            store.read(key, start: pos, end: pos + 4, total: 100) { bytes, total in
                precondition(bytes == expected.map { Data($0) })
                precondition(total == (expected == nil ? nil : 100))
                done.signal()
            }
            precondition(done.wait(timeout: .now() + 3) == .success)
        }
        cache.store(Data(0..<6), key: key, start: 0, total: 100)
        cache.store(Data(6..<12), key: key, start: 6, total: 100)
        expect(cache, 3, [3, 4, 5])
        cache.store(Data(12..<18), key: key, start: 12, total: 100)
        expect(cache, 6, nil)
        let reopened = CinemaDiskCache(root: root, limit: 12)
        expect(reopened, 0, [0, 1, 2, 3])
        expect(reopened, 14, [14, 15, 16, 17])
        let files = try FileManager.default.contentsOfDirectory(at: root, includingPropertiesForKeys: nil)
        precondition(files.count == 2)
        for file in files { try Data(repeating: 0, count: 6).write(to: file) }
        expect(reopened, 0, nil)
        expect(reopened, 12, nil)
        print("Disk budget, LRU, reopen, partial offsets and corruption checks passed")
    }

    static func main() throws {
        try checkDisk()
        let base = URL(string: CommandLine.arguments[1])!
        let size: Int64 = 64 * 1024 * 1024
        var buffer = [CChar](repeating: 0, count: 4096)
        let cues = CinemaSeekIndex(points: [.init(time: 2, offset: 8), .init(time: 10, offset: 99)])
        precondition(cues.offset(at: 1) == nil && cues.offset(at: .nan) == nil)
        precondition(cues.offset(at: 9.99) == 8 && cues.offset(at: 10) == 99)
        let hint = CinemaReader(url: base.appendingPathComponent("hint"))
        hint.prepare(background: false)
        precondition(hint.size() == size)
        Thread.sleep(forTimeInterval: 0.35)
        precondition(!hint.didFail && hint.seek(size - 113) == size - 113)
        precondition(hint.read(&buffer, 113) > 0)
        hint.cancel()
        print("Cue selection and speculative tail failure isolation passed")
        for path in ["normal", "drop"] {
            let url = base.appendingPathComponent(path)
            let reader = CinemaReader(url: url)
            defer { reader.cancel() }
            if path == "normal" {
                reader.prepare()
                precondition(!reader.claim(base))
                precondition(reader.claim(url))
            }
            precondition(reader.size() == size)
            precondition(reader.seek(-1) == -1 && reader.seek(size + 1) == -1)
            for pos: Int64 in [0, 131072, size - 113, 42 * 1024 * 1024, 0, size] {
                precondition(reader.seek(pos) == pos)
                let n = reader.read(&buffer, UInt64(buffer.count))
                if pos == size { precondition(n == 0); continue }
                precondition(n > 0 && n <= size - pos)
                for i in 0..<Int(n) {
                    precondition(UInt8(bitPattern: buffer[i]) == UInt8((pos + Int64(i)) % 251))
                }
            }
            reader.cancel()
            precondition(reader.read(&buffer, 1) == -1)
        }
        for path in ["wrong", "ignored", "truncated"] {
            let reader = CinemaReader(url: base.appendingPathComponent(path))
            defer { reader.cancel() }
            _ = reader.size()
            _ = reader.seek(1024)
            precondition(reader.read(&buffer, 1) == -1 && reader.didFail)
        }
        let slowURL = base.appendingPathComponent("promote")
        let slow = CinemaReader(url: slowURL)
        slow.prepare()
        Thread.sleep(forTimeInterval: 1.4)
        let promoted = Date()
        precondition(slow.claim(slowURL))
        precondition(slow.size() == size && Date().timeIntervalSince(promoted) < 1)
        slow.cancel()
        print("Stalled prefetch promotion passed")
        let stalled = CinemaReader(url: base.appendingPathComponent("stall"))
        DispatchQueue.global().asyncAfter(deadline: .now() + 0.1) { stalled.cancel() }
        let start = Date()
        precondition(stalled.size() == -1 && Date().timeIntervalSince(start) < 2)
        print("Range, seek, EOF, partial retry, rejected responses and cancellation passed")

        func readExact(_ reader: CinemaReader, count: Int) {
            var pos: Int64 = 0
            var chunk = [CChar](repeating: 0, count: 65536)
            while Int(pos) < count {
                let want = UInt64(min(chunk.count, count - Int(pos)))
                let n = reader.read(&chunk, want)
                precondition(n > 0, "short read at \(pos), didFail=\(reader.didFail)")
                for i in 0..<Int(n) {
                    precondition(UInt8(bitPattern: chunk[i]) == UInt8((pos + Int64(i)) % 251),
                                 "byte mismatch at \(pos + Int64(i))")
                }
                pos += n
            }
        }

        // 1. Slow HoL hedging: primary drips ~64 KB/s, alternate overtakes & trims overlap cleanly.
        var slowCfg = CinemaReader.Config.default
        slowCfg.slowHedgeDelay = 0.25
        slowCfg.slowHedgeMinBytesPerSecond = 256 * 1024
        slowCfg.slowHedgeMinRemainingBytes = 128 * 1024
        slowCfg.watchdogInterval = 0.05
        slowCfg.headerSize = 1024 * 1024
        let slowHedgeReader = CinemaReader(url: base.appendingPathComponent("slow-hedge"), config: slowCfg)
        let slowStart = Date()
        precondition(slowHedgeReader.size() == size)
        readExact(slowHedgeReader, count: 1024 * 1024)
        precondition(!slowHedgeReader.didFail && Date().timeIntervalSince(slowStart) < 2.0)
        slowHedgeReader.cancel()
        print("Slow HoL hedging takeover and overlap trimming passed")

        // 2. Failing slow-hedge alternate (503) must never kill healthy primary.
        var altFailCfg = slowCfg
        altFailCfg.headerSize = 512 * 1024
        let altFailReader = CinemaReader(url: base.appendingPathComponent("slow-hedge-alt-fail"), config: altFailCfg)
        precondition(altFailReader.size() == size)
        readExact(altFailReader, count: 512 * 1024)
        precondition(!altFailReader.didFail)
        altFailReader.cancel()
        print("Failing slow-hedge alternate isolation passed")

        // 3. Idle stall timeout cancels silent connection and resumes via Range at exact offset.
        var idleCfg = CinemaReader.Config.default
        idleCfg.slowHedgeDelay = 60
        idleCfg.idleTimeout = 0.45
        idleCfg.watchdogInterval = 0.05
        idleCfg.headerSize = 512 * 1024
        let idleReader = CinemaReader(url: base.appendingPathComponent("idle-stall"), config: idleCfg)
        let idleStart = Date()
        precondition(idleReader.size() == size)
        readExact(idleReader, count: 512 * 1024)
        precondition(!idleReader.didFail && Date().timeIntervalSince(idleStart) < 2.5)
        idleReader.cancel()
        print("Silent idle timeout and range resume passed")
    }
}
