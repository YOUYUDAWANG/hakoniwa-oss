import Compression
import Foundation
import SQLite3

// MARK: - 移动端原生 SQLite3 三语离线词典（Tomoshi JMdict + ECDICT + CC-CEDICT）

final class BookOfflineDictionary: @unchecked Sendable {
    static let shared = BookOfflineDictionary()

    private static let activeLock = NSLock()
    private static var _active: BookOfflineDictionary?

    /// 当前活跃的离线词典实例：默认兼容 `.shared`，macOS 切账号后隔离到该账号作用域目录。
    static var active: BookOfflineDictionary {
        activeLock.lock()
        defer { activeLock.unlock() }
        return _active ?? shared
    }

    static func setActive(_ dictionary: BookOfflineDictionary?) {
        activeLock.lock()
        let old = _active
        _active = dictionary
        activeLock.unlock()
        if let old, old !== dictionary, old !== shared {
            old.close()
        }
    }

    static func forAccount(scope: String, fileManager: FileManager = .default) -> BookOfflineDictionary {
        ShuxiAccountStorage.makeOfflineDictionary(scope: scope, fileManager: fileManager)
    }

    let dbURL: URL
    private let lock = NSLock()
    private var db: OpaquePointer?

    /// 内置高危中日同形异义词兜底（无词典包时也立即可用）
    static let builtinJaCautions: [String: (reading: String, gloss: String, caution: String)] = [
        "遠慮": ("えんりょ", "客气、拘束、顾忌；婉拒", "与中文「深谋远虑」相反，现代日语主指因顾忌他人而克制、客气或谢绝。"),
        "面倒": ("めんどう", "麻烦、棘手；照料（面倒を見る）", "不仅指「麻烦事」，配「を見る」时是「照顾、照看」。"),
        "始末": ("しまつ", "善后收拾、处理；糟糕的结局/下场", "叙述句末常表「结果闹成那样糟糕收场」，并非单纯中性经过。"),
        "体裁": ("ていさい", "体面、外观、门面", "主要指外在体面与顾及面子，不是中文的文体样式。"),
        "分別": ("ふんべつ", "懂事理的辨别力、分寸感", "读 ふんべつ 指明辨是非的分寸考量，非「离别分别」。"),
        "我慢": ("がまん", "忍耐、克制、硬撑", "非中文「骄傲自满」，而是克制忍耐。"),
        "手紙": ("てがみ", "书信、信件", "指书信，非卫生纸。"),
        "丈夫": ("じょうぶ", "结实、健康、牢固", "形容身体硬朗或物品结实，非配偶。"),
        "娘": ("むすめ", "女儿；年轻姑娘", "指女儿或姑娘，非母亲。"),
        "愛人": ("あいじん", "情人、婚外恋人", "现代日语多指婚外情对象，不可直译成合法配偶。"),
        "一応": ("いちおう", "姑且、大致上、先试着", "常隐含「虽不完全满意但姑且如此」的退步语气。"),
        "結構": ("けっこう", "足够了/不必了（婉拒）；相当不错", "对话中「結構です」多为婉拒「不用了」。"),
        "適当": ("てきとう", "敷衍应付；正式语境指「恰当」", "评价人或行为时常带负面「随便应付」，须依上下文辨正负。"),
        "微妙": ("びみょう", "难说、有点悬；精细微妙", "现代叙事常含「不太好直说/有点尴尬」。"),
        "迷惑": ("めいわく", "给别人添的麻烦、困扰", "非心理上的「疑惑不解」，而是打扰麻烦别人。"),
        "深刻": ("しんこく", "事态严峻、沉重棘手", "多指危机严重沉重，一般不用于夸思想深邃。"),
        "必死": ("ひっし", "拼尽全力、拚命", "强调竭尽全力投入，未必字面赴死。"),
        "処分": ("しょぶん", "处理掉（物品/职务）、处分", "日常丢弃或处理旧物也用「処分」。"),
        "切ない": ("せつない", "揪心、酸楚、郁结难言", "非「切近/恳切」。"),
        "地道": ("じみち", "踏踏实实、稳扎稳打", "与中文「地道正宗」无关。"),
        "工作": ("こうさく", "手工制作；暗中活动策反", "非中文泛指的职业「工作」。"),
        "怪我": ("けが", "受伤、外伤", "非「责怪我」。"),
        "得意": ("とくい", "拿手擅长；沾沾自喜", "最高频义项是「擅长、拿手」。"),
        "邪魔": ("じゃま", "妨碍、打扰、碍事", "多指妨碍打扰，非中文「妖魔邪祟」。"),
        "素直": ("すなお", "坦率顺从、不拧巴矫情", "非中文「朴素老实」，重在心理通透不别扭。"),
        "世間": ("せけん", "世俗社会目光、周围人情世态", "日语语境重「周围人的目光与舆论共同体」。"),
    ]

    init(dbURL: URL? = nil) {
        self.dbURL = dbURL ?? BookLocalStore.shared.root.appendingPathComponent("reading_dicts.db")
    }

    deinit {
        close()
    }

    var isInstalled: Bool {
        guard let attrs = try? FileManager.default.attributesOfItem(atPath: dbURL.path),
              let sz = attrs[.size] as? NSNumber else { return false }
        return sz.int64Value > 4096
    }

    var sizeMB: Double {
        guard let attrs = try? FileManager.default.attributesOfItem(atPath: dbURL.path),
              let sz = attrs[.size] as? NSNumber else { return 0 }
        return (sz.doubleValue / (1024 * 1024) * 10).rounded() / 10
    }

    func close() {
        lock.lock(); defer { lock.unlock() }
        if let db {
            sqlite3_close(db)
            self.db = nil
        }
    }

    func deleteLocal() {
        close()
        try? FileManager.default.removeItem(at: dbURL)
    }

    private func openLocked() -> OpaquePointer? {
        if let db { return db }
        guard isInstalled else { return nil }
        var conn: OpaquePointer?
        let flags = SQLITE_OPEN_READONLY | SQLITE_OPEN_NOMUTEX
        if sqlite3_open_v2(dbURL.path, &conn, flags, nil) == SQLITE_OK {
            sqlite3_exec(conn, "PRAGMA query_only = ON;", nil, nil, nil)
            self.db = conn
            return conn
        }
        if let conn { sqlite3_close(conn) }
        return nil
    }

    /// 离线三语统一快查（<3ms）。优先按语种查本地 SQLite，日语同时合并内置同形异义警戒。
    func lookup(surface rawSurface: String, lang rawLang: String = "ja") -> BookLookupEntry? {
        let surf = rawSurface.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !surf.isEmpty else { return nil }
        let lang = detectLang(surf, hint: rawLang)
        lock.lock(); defer { lock.unlock() }
        let conn = openLocked()
        switch lang {
        case "en":
            return lookupEnglishLocked(surf, conn: conn)
        case "zh":
            if let zh = lookupChineseLocked(surf, conn: conn) { return zh }
            return lookupJapaneseLocked(surf, conn: conn)
        default:
            if let ja = lookupJapaneseLocked(surf, conn: conn) { return ja }
            if let zh = lookupChineseLocked(surf, conn: conn) { return zh }
            return nil
        }
    }

    /// 面向漫画气泡与扫描页 OCR 切片的最长前缀匹配与基础日语词形还原查词。
    func lookupPrefix(in rawSlice: String, lang rawLang: String = "ja") -> (matched: String, entry: BookLookupEntry?) {
        let punct = CharacterSet.whitespacesAndNewlines
            .union(.punctuationCharacters)
            .union(CharacterSet(charactersIn: "「『（(【[「\"'、。！？!?…・〜～ー"))
        var clean = rawSlice.trimmingCharacters(in: .whitespacesAndNewlines)
        while let first = clean.unicodeScalars.first, punct.contains(first) {
            clean.removeFirst()
        }
        guard !clean.isEmpty else { return ("", nil) }

        if let first = clean.unicodeScalars.first,
           (0x41...0x5A).contains(first.value) || (0x61...0x7A).contains(first.value) {
            let word = String(clean.prefix(while: { ch in
                ch.isASCII && (ch.isLetter || ch == "-" || ch == "'")
            }))
            let token = word.isEmpty ? String(clean.prefix(1)) : word
            return (token, lookup(surface: token, lang: "en"))
        }

        let deinflections: [(suffix: String, stems: [String])] = [
            ("っている", ["る", "う", "つ"]), ("ていた", ["る", "う", "つ"]), ("ていない", ["る", "う", "つ"]),
            ("ちゃう", ["る"]), ("ちゃった", ["る"]),
            ("ないで", ["る", "う", "く", "す"]), ("なかった", ["る", "う", "く", "す", "い"]),
            ("ました", ["る", "う", "く", "ぐ", "す", "つ", "ぬ", "ぶ", "む"]),
            ("ません", ["る", "う", "く", "ぐ", "す", "つ", "ぬ", "ぶ", "む"]),
            ("ます", ["る", "う", "く", "ぐ", "す", "つ", "ぬ", "ぶ", "む"]),
            ("ない", ["る", "う", "く", "す", "い"]), ("たい", ["る", "う", "く", "す", "む"]),
            ("った", ["る", "う", "つ"]), ("って", ["る", "う", "つ"]),
            ("いた", ["く"]), ("いて", ["く"]),
            ("いだ", ["ぐ"]), ("いで", ["ぐ"]),
            ("した", ["する", "す"]), ("して", ["する", "す"]),
            ("んだ", ["む", "ぶ", "ぬ"]), ("んで", ["む", "ぶ", "ぬ"]),
            ("かった", ["い"]), ("くて", ["い"]), ("ければ", ["い"]),
            ("られる", ["る"]), ("れる", ["る", "う", "く", "す"]),
        ]

        let maxLen = min(12, clean.count)
        for len in stride(from: maxLen, through: 1, by: -1) {
            let sub = String(clean.prefix(len))
            if let hit = lookup(surface: sub, lang: rawLang) {
                return (sub, hit)
            }
            if sub.count >= 2 && (rawLang.hasPrefix("ja") || detectLang(sub, hint: rawLang) == "ja") {
                for rule in deinflections where sub.hasSuffix(rule.suffix) && sub.count > rule.suffix.count {
                    let stem = String(sub.dropLast(rule.suffix.count))
                    for ending in rule.stems {
                        let cand = stem + ending
                        if let hit = lookup(surface: cand, lang: "ja") {
                            return (sub, hit)
                        }
                    }
                }
            }
        }

        let stop = CharacterSet(charactersIn: "はがをにでとへやもかのねよなだ！!？?。、…「」『』（）()\n\r ")
        var token = ""
        for ch in clean.prefix(6) {
            if let sc = ch.unicodeScalars.first, stop.contains(sc), !token.isEmpty { break }
            token.append(ch)
        }
        return (token.isEmpty ? String(clean.prefix(1)) : token, nil)
    }

    private func detectLang(_ word: String, hint: String) -> String {
        let asciiLetters = word.unicodeScalars.filter { (0x41...0x5A).contains($0.value) || (0x61...0x7A).contains($0.value) }.count
        if asciiLetters * 2 >= max(1, word.count) { return "en" }
        let hasKana = word.unicodeScalars.contains { (0x3040...0x30FF).contains($0.value) }
        if hasKana { return "ja" }
        let h = hint.lowercased()
        if h.hasPrefix("zh") { return "zh" }
        if h.hasPrefix("en") { return "en" }
        return "ja"
    }

    private func lookupJapaneseLocked(_ surf: String, conn: OpaquePointer?) -> BookLookupEntry? {
        let caution = Self.builtinJaCautions[surf]
        if let conn {
            let sql = """
            SELECT e.headword, e.reading, e.jlpt, e.pos, e.senses_zh, e.senses_en,
                   e.sense_notes, e.variant_note, e.verb_pair_note,
                   c.summary, c.note, c.register, c.collocation, c.pitfall
            FROM ja_forms f
            JOIN ja_entries e ON e.entry_id = f.entry_id
            LEFT JOIN ja_contrast c ON c.entry_id = e.entry_id
            WHERE f.form = ?
            ORDER BY e.is_common DESC, COALESCE(e.freq_rank, 999999) ASC, f.is_kana ASC
            LIMIT 1
            """
            var stmt: OpaquePointer?
            if sqlite3_prepare_v2(conn, sql, -1, &stmt, nil) == SQLITE_OK {
                defer { sqlite3_finalize(stmt) }
                sqlite3_bind_text(stmt, 1, surf, -1, unsafeBitCast(-1, to: sqlite3_destructor_type.self))
                if sqlite3_step(stmt) == SQLITE_ROW {
                    let headword = Self.colText(stmt, 0).isEmpty ? surf : Self.colText(stmt, 0)
                    let reading = Self.colText(stmt, 1).isEmpty ? (caution?.reading ?? "") : Self.colText(stmt, 1)
                    let jlpt = Self.colText(stmt, 2)
                    let pos = Self.shortJaPos(Self.parseStringArray(Self.colText(stmt, 3)))
                    let sensesZh = Self.parseStringArray(Self.colText(stmt, 4))
                    let sensesEn = Self.parseStringArray(Self.colText(stmt, 5))
                    let variantNote = Self.colText(stmt, 7)
                    let verbPairNote = Self.colText(stmt, 8)
                    let cSummary = Self.colText(stmt, 9)
                    let cNote = Self.colText(stmt, 10)
                    let cReg = Self.colText(stmt, 11)
                    let cColloc = Self.colText(stmt, 12)
                    let cPitfall = Self.colText(stmt, 13)

                    let allSenses = sensesZh.isEmpty ? sensesEn : sensesZh
                    var primary = allSenses.first ?? (caution?.gloss ?? "")
                    if primary.isEmpty, let c = caution { primary = c.gloss }

                    var l2Parts: [String] = []
                    if let c = caution { l2Parts.append(c.caution) }
                    if !cNote.isEmpty {
                        let reg = cReg.isEmpty ? "" : "（\(cReg)）"
                        let col = cColloc.isEmpty ? "" : " 例：\(cColloc)"
                        l2Parts.append("中日辨析\(reg)：\(cNote)\(col)")
                    } else if !cSummary.isEmpty {
                        l2Parts.append("中日辨析：\(cSummary)")
                    }
                    if !cPitfall.isEmpty { l2Parts.append("常见误用：\(cPitfall)") }
                    if !variantNote.isEmpty && l2Parts.count < 2 { l2Parts.append(String(variantNote.prefix(180))) }
                    if !verbPairNote.isEmpty && l2Parts.count < 2 { l2Parts.append(String(verbPairNote.prefix(180))) }

                    return BookLookupEntry(
                        targetKind: "lexicon",
                        targetKey: headword,
                        lang: "ja",
                        surface: headword,
                        reading: reading,
                        pos: pos,
                        jlpt: jlpt,
                        senses: Array(allSenses.prefix(5)),
                        hintChannel: "offline_sqlite",
                        l1: primary,
                        l2: l2Parts.joined(separator: " ")
                    )
                }
            }
        }
        if let caution {
            return BookLookupEntry(
                targetKind: "lexicon",
                targetKey: surf,
                lang: "ja",
                surface: surf,
                reading: caution.reading,
                senses: [caution.gloss],
                hintChannel: "builtin_caution",
                l1: caution.gloss,
                l2: caution.caution
            )
        }
        return nil
    }

    private func lookupEnglishLocked(_ surf: String, conn: OpaquePointer?) -> BookLookupEntry? {
        guard let conn else { return nil }
        let low = surf.lowercased()
        var candidates = [low]
        if low.hasSuffix("ies") && low.count > 4 { candidates.append(String(low.dropLast(3)) + "y") }
        if low.hasSuffix("es") && low.count > 3 { candidates.append(String(low.dropLast(2))) }
        if low.hasSuffix("s") && low.count > 2 { candidates.append(String(low.dropLast(1))) }
        if low.hasSuffix("ed") && low.count > 3 {
            candidates.append(String(low.dropLast(2)))
            candidates.append(String(low.dropLast(1)))
        }
        if low.hasSuffix("ing") && low.count > 4 {
            candidates.append(String(low.dropLast(3)))
            candidates.append(String(low.dropLast(3)) + "e")
        }

        let sql = "SELECT word, display_word, phonetic, gloss_zh, definition_en, pos FROM en_entries WHERE word = ? LIMIT 1"
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(conn, sql, -1, &stmt, nil) == SQLITE_OK else { return nil }
        defer { sqlite3_finalize(stmt) }
        for cand in candidates {
            sqlite3_reset(stmt)
            sqlite3_clear_bindings(stmt)
            sqlite3_bind_text(stmt, 1, cand, -1, unsafeBitCast(-1, to: sqlite3_destructor_type.self))
            if sqlite3_step(stmt) == SQLITE_ROW {
                let word = Self.colText(stmt, 1).isEmpty ? Self.colText(stmt, 0) : Self.colText(stmt, 1)
                let phonetic = Self.colText(stmt, 2)
                let glossLines = Self.colText(stmt, 3).split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
                let enLines = Self.colText(stmt, 4).split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
                let pos = Self.colText(stmt, 5)
                let primary = glossLines.prefix(2).joined(separator: "；")
                return BookLookupEntry(
                    targetKind: "lexicon",
                    targetKey: word.lowercased(),
                    lang: "en",
                    surface: word,
                    reading: phonetic.isEmpty ? "" : "/\(phonetic)/",
                    pos: pos,
                    senses: Array((glossLines.isEmpty ? enLines : glossLines).prefix(5)),
                    hintChannel: "offline_sqlite",
                    l1: primary.isEmpty ? (enLines.first ?? "") : primary,
                    l2: enLines.prefix(2).joined(separator: "; ")
                )
            }
        }
        return nil
    }

    private func lookupChineseLocked(_ surf: String, conn: OpaquePointer?) -> BookLookupEntry? {
        guard let conn else { return nil }
        let sql = "SELECT headword, traditional, pinyin, gloss FROM zh_entries WHERE headword = ? OR traditional = ? LIMIT 1"
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(conn, sql, -1, &stmt, nil) == SQLITE_OK else { return nil }
        defer { sqlite3_finalize(stmt) }
        sqlite3_bind_text(stmt, 1, surf, -1, unsafeBitCast(-1, to: sqlite3_destructor_type.self))
        sqlite3_bind_text(stmt, 2, surf, -1, unsafeBitCast(-1, to: sqlite3_destructor_type.self))
        guard sqlite3_step(stmt) == SQLITE_ROW else { return nil }
        let head = Self.colText(stmt, 0)
        let pinyin = Self.colText(stmt, 2)
        let senses = Self.colText(stmt, 3).split(separator: "/").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        return BookLookupEntry(
            targetKind: "lexicon",
            targetKey: head,
            lang: "zh",
            surface: head,
            reading: pinyin,
            senses: Array(senses.prefix(5)),
            hintChannel: "offline_sqlite",
            l1: senses.prefix(3).joined(separator: "；")
        )
    }

    /// 流式解压 RFC 1952 `.gz` 文件为最终 SQLite 数据库并原子替换（峰值内存 < 2 MB）。
    func installFromGzipFile(_ gzURL: URL) throws {
        let dir = dbURL.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        BookLocalStore.excludeFromBackup(dir)

        let partURL = dir.appendingPathComponent(".reading_dicts.db.part")
        try? FileManager.default.removeItem(at: partURL)
        FileManager.default.createFile(atPath: partURL.path, contents: nil)
        defer { try? FileManager.default.removeItem(at: partURL) }

        try Self.gunzipFile(from: gzURL, to: partURL)

        // 校验 SQLite3 文件头 "SQLite format 3\0"
        let checkFH = try FileHandle(forReadingFrom: partURL)
        let header = (try? checkFH.read(upToCount: 16)) ?? Data()
        try? checkFH.close()
        guard String(decoding: header.prefix(15), as: UTF8.self) == "SQLite format 3" else {
            throw NSError(domain: "BookOfflineDictionary", code: 2, userInfo: [NSLocalizedDescriptionKey: "词典包解压后校验失败"])
        }

        close()
        if FileManager.default.fileExists(atPath: dbURL.path) {
            _ = try FileManager.default.replaceItemAt(dbURL, withItemAt: partURL)
        } else {
            try FileManager.default.moveItem(at: partURL, to: dbURL)
        }
        BookLocalStore.excludeFromBackup(dbURL)
    }

    static func gunzipFile(from srcURL: URL, to dstURL: URL) throws {
        let input = try FileHandle(forReadingFrom: srcURL)
        defer { try? input.close() }
        let output = try FileHandle(forWritingTo: dstURL)
        defer { try? output.close() }

        guard let hdr = try input.read(upToCount: 10), hdr.count == 10,
              hdr[0] == 0x1F, hdr[1] == 0x8B, hdr[2] == 0x08 else {
            throw NSError(domain: "BookOfflineDictionary", code: 1, userInfo: [NSLocalizedDescriptionKey: "不是有效的 GZIP 词典包"])
        }
        let flags = hdr[3]
        if (flags & 0x04) != 0 { // FEXTRA
            guard let xlenData = try input.read(upToCount: 2), xlenData.count == 2 else { throw CocoaError(.fileReadCorruptFile) }
            let xlen = Int(xlenData[0]) | (Int(xlenData[1]) << 8)
            _ = try input.read(upToCount: xlen)
        }
        func skipCString() throws {
            while let b = try input.read(upToCount: 1), let first = b.first {
                if first == 0 { break }
            }
        }
        if (flags & 0x08) != 0 { try skipCString() } // FNAME
        if (flags & 0x10) != 0 { try skipCString() } // FCOMMENT
        if (flags & 0x02) != 0 { _ = try input.read(upToCount: 2) } // FHCRC

        var stream = compression_stream(dst_ptr: UnsafeMutablePointer<UInt8>(bitPattern: 1)!, dst_size: 0, src_ptr: UnsafePointer<UInt8>(bitPattern: 1)!, src_size: 0, state: nil)
        guard compression_stream_init(&stream, COMPRESSION_STREAM_DECODE, COMPRESSION_ZLIB) == COMPRESSION_STATUS_OK else {
            throw NSError(domain: "BookOfflineDictionary", code: 3, userInfo: [NSLocalizedDescriptionKey: "解压引擎初始化失败"])
        }
        defer { compression_stream_destroy(&stream) }

        let bufSize = 65536
        let dstBuf = UnsafeMutablePointer<UInt8>.allocate(capacity: bufSize)
        defer { dstBuf.deallocate() }

        var eof = false
        while true {
            let chunk: Data
            if !eof {
                chunk = (try input.read(upToCount: bufSize)) ?? Data()
                if chunk.isEmpty { eof = true }
            } else {
                chunk = Data()
            }

            let finished: Bool = try chunk.withUnsafeBytes { srcRaw in
                if let base = srcRaw.bindMemory(to: UInt8.self).baseAddress {
                    stream.src_ptr = base
                    stream.src_size = chunk.count
                } else {
                    stream.src_size = 0
                }
                while true {
                    stream.dst_ptr = dstBuf
                    stream.dst_size = bufSize
                    let status = compression_stream_process(&stream, eof ? Int32(COMPRESSION_STREAM_FINALIZE.rawValue) : 0)
                    let produced = bufSize - stream.dst_size
                    if produced > 0 {
                        try output.write(contentsOf: Data(bytesNoCopy: dstBuf, count: produced, deallocator: .none))
                    }
                    if status == COMPRESSION_STATUS_END { return true }
                    if status == COMPRESSION_STATUS_ERROR {
                        throw NSError(domain: "BookOfflineDictionary", code: 4, userInfo: [NSLocalizedDescriptionKey: "词典包解压中断"])
                    }
                    if stream.src_size == 0 && produced == 0 { return eof }
                }
            }
            if finished { break }
        }
    }

    private static func colText(_ stmt: OpaquePointer?, _ idx: Int32) -> String {
        guard let cstr = sqlite3_column_text(stmt, idx) else { return "" }
        return String(cString: cstr)
    }

    private static func parseStringArray(_ raw: String) -> [String] {
        guard !raw.isEmpty, let data = raw.data(using: .utf8),
              let arr = try? JSONDecoder().decode([String].self, from: data) else { return [] }
        return arr
    }

    private static func shortJaPos(_ pos: [String]) -> String {
        let joined = pos.joined(separator: " ").lowercased()
        if joined.contains("adverb") { return "副词" }
        if joined.contains("i-adjective") || joined.contains("keiyoushi") { return "形容词" }
        if joined.contains("adjectival noun") || joined.contains("keiyodoshi") { return "形容动词" }
        if joined.contains("verb") && !joined.contains("noun") { return "动词" }
        if joined.contains("noun") { return "名词" }
        if joined.contains("conjunction") { return "接续词" }
        if joined.contains("expression") { return "惯用表达" }
        return String((pos.first ?? "").prefix(14))
    }
}

// MARK: - 离线词典下载管理器（UI 状态绑定）

@Observable
@MainActor
final class BookOfflineDictionaryManager {
    static let shared = BookOfflineDictionaryManager()

    @ObservationIgnored private(set) var dictionary: BookOfflineDictionary
    var isInstalled: Bool
    var sizeMB: Double
    var downloading = false
    var progress: Double = 0
    var statusText: String = ""
    var serverStatus: BookMobileDictStatus?

    init(dictionary: BookOfflineDictionary = .active) {
        self.dictionary = dictionary
        self.isInstalled = dictionary.isInstalled
        self.sizeMB = dictionary.sizeMB
    }

    func switchDictionary(_ dictionary: BookOfflineDictionary) {
        self.dictionary = dictionary
        statusText = ""
        refreshLocalState()
    }

    func refreshLocalState() {
        isInstalled = dictionary.isInstalled
        sizeMB = dictionary.sizeMB
    }

    func fetchServerStatus(client: LifeClient?) async {
        refreshLocalState()
        guard let client else { return }
        serverStatus = try? await client.get("api/books/dict/status", as: BookMobileDictStatus.self, owner: true)
    }

    func download(client: LifeClient) async {
        guard !downloading else { return }
        downloading = true
        progress = 0.02
        statusText = "正在下载离线词典…"
        defer { downloading = false }
        let targetDict = dictionary
        do {
            var req = try client.buildRequest("api/books/dict/mobile", method: "GET", body: nil, owner: true, accept: "application/gzip", contentType: nil)
            req.timeoutInterval = 600
            let cfg = URLSessionConfiguration.ephemeral
            cfg.httpShouldSetCookies = false
            cfg.timeoutIntervalForRequest = 180
            let sess = URLSession(configuration: cfg)
            defer { sess.finishTasksAndInvalidate() }

            let tracker = DictDownloadTracker { [weak self] p in
                self?.progress = min(0.88, p * 0.88)
            }
            let (temp, resp) = try await sess.download(for: req, delegate: tracker)
            defer { try? FileManager.default.removeItem(at: temp) }
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            guard (200..<300).contains(code) else {
                statusText = code == 404 ? "服务器尚未构建离线词典包" : "下载失败（\(code)）"
                return
            }
            statusText = "正在解压词典库…"
            progress = 0.92
            try await Task.detached(priority: .userInitiated) {
                try targetDict.installFromGzipFile(temp)
            }.value
            progress = 1.0
            refreshLocalState()
            statusText = "三语离线词典已就绪（\(String(format: "%.1f", sizeMB)) MB）"
        } catch {
            statusText = "下载失败：\(error.localizedDescription)"
        }
    }

    func deleteLocal() {
        dictionary.deleteLocal()
        refreshLocalState()
        statusText = "已清理本机离线词典"
    }
}

private final class DictDownloadTracker: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    private let onProgress: @MainActor (Double) -> Void
    private var obs: NSKeyValueObservation?
    init(_ onProgress: @escaping @MainActor (Double) -> Void) { self.onProgress = onProgress }
    func urlSession(_ session: URLSession, didCreateTask task: URLSessionTask) {
        obs = task.progress.observe(\.fractionCompleted, options: [.new]) { [onProgress] prog, _ in
            let v = prog.fractionCompleted
            Task { @MainActor in onProgress(v) }
        }
    }
}
