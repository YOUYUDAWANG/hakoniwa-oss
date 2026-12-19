import Foundation
import CoreGraphics

struct LyricWord: Codable, Equatable, Sendable {
    let offsetMS: Double
    let durationMS: Double
    let text: String

    init(offsetMS: Double, durationMS: Double, text: String) {
        self.offsetMS = offsetMS
        self.durationMS = durationMS
        self.text = text
    }

    init(from decoder: Decoder) throws {
        var container = try decoder.unkeyedContainer()
        let off = try container.decode(Double.self)
        let dur = try container.decode(Double.self)
        let str = try container.decode(String.self)
        self.offsetMS = max(0, off)
        self.durationMS = max(1, dur)
        self.text = str
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.unkeyedContainer()
        try container.encode(offsetMS)
        try container.encode(durationMS)
        try container.encode(text)
    }
}

struct LyricBackgroundVocal: Codable, Equatable, Sendable {
    let t: Double?
    let text: String
    let sub: String?
    let d: Double?
    let w: [LyricWord]?

    init(t: Double? = nil, text: String, sub: String? = nil, d: Double? = nil, w: [LyricWord]? = nil) {
        self.t = t
        self.text = text
        self.sub = sub
        self.d = d
        self.w = w
    }

    enum CodingKeys: String, CodingKey { case t, text, sub, d, w }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.t = try? c.decodeIfPresent(Double.self, forKey: .t)
        self.text = (try? c.decodeIfPresent(String.self, forKey: .text)) ?? ""
        self.sub = try? c.decodeIfPresent(String.self, forKey: .sub)
        self.d = try? c.decodeIfPresent(Double.self, forKey: .d)
        self.w = try? c.decodeIfPresent([LyricWord].self, forKey: .w)
    }

    var endMS: Double? {
        guard let t, t.isFinite else { return nil }
        if let d, d.isFinite, d > 0 { return t + d }
        if let last = w?.last { return t + last.offsetMS + last.durationMS }
        return nil
    }
}

struct LyricLinePayload: Codable, Equatable, Sendable {
    let t: Double?          // milliseconds from track start
    let text: String
    let sub: String?        // translation
    let d: Double?          // duration in ms
    let duet: Bool?
    let w: [LyricWord]?     // optional word-by-word timing tuples [[offMS, durMS, text], ...]
    let bg: [LyricBackgroundVocal]?

    init(
        t: Double? = nil,
        text: String,
        sub: String? = nil,
        d: Double? = nil,
        duet: Bool? = nil,
        w: [LyricWord]? = nil,
        bg: [LyricBackgroundVocal]? = nil
    ) {
        self.t = t
        self.text = text
        self.sub = sub
        self.d = d
        self.duet = duet
        self.w = w
        self.bg = bg
    }

    enum CodingKeys: String, CodingKey { case t, text, sub, d, duet, w, bg }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.t = try? c.decodeIfPresent(Double.self, forKey: .t)
        self.text = (try? c.decodeIfPresent(String.self, forKey: .text)) ?? ""
        self.sub = try? c.decodeIfPresent(String.self, forKey: .sub)
        self.d = try? c.decodeIfPresent(Double.self, forKey: .d)
        self.duet = try? c.decodeIfPresent(Bool.self, forKey: .duet)
        self.w = try? c.decodeIfPresent([LyricWord].self, forKey: .w)
        self.bg = try? c.decodeIfPresent([LyricBackgroundVocal].self, forKey: .bg)
    }
}

struct LyricsDocument: Codable, Equatable, Sendable {
    let synced: Bool
    let lines: [LyricLinePayload]
    let from: String?
    let cid: String?
    let hidden: Bool?
    let offsetMS: Int?
    let note: String?
    let checking: Bool?

    init(synced: Bool, lines: [LyricLinePayload], from: String? = nil, cid: String? = nil,
         hidden: Bool? = nil, offsetMS: Int? = nil, note: String? = nil, checking: Bool? = nil) {
        self.synced = synced
        self.lines = lines
        self.from = from
        self.cid = cid
        self.hidden = hidden
        self.offsetMS = offsetMS
        self.note = note
        self.checking = checking
    }

    enum CodingKeys: String, CodingKey {
        case synced, lines, from, cid, hidden, note, checking
        case offsetMS = "offset_ms"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.synced = (try? c.decodeIfPresent(Bool.self, forKey: .synced)) ?? false
        self.lines = (try? c.decodeIfPresent([LyricLinePayload].self, forKey: .lines)) ?? []
        self.from = try? c.decodeIfPresent(String.self, forKey: .from)
        self.cid = try? c.decodeIfPresent(String.self, forKey: .cid)
        self.hidden = try? c.decodeIfPresent(Bool.self, forKey: .hidden)
        if let intMS = try? c.decodeIfPresent(Int.self, forKey: .offsetMS) {
            self.offsetMS = intMS
        } else if let dblMS = try? c.decodeIfPresent(Double.self, forKey: .offsetMS) {
            self.offsetMS = Int(round(dblMS))
        } else {
            self.offsetMS = nil
        }
        self.note = try? c.decodeIfPresent(String.self, forKey: .note)
        self.checking = try? c.decodeIfPresent(Bool.self, forKey: .checking)
    }

    var isHidden: Bool { hidden == true }
    var isChecking: Bool { checking == true }
    var effectiveOffsetSeconds: Double { Double(offsetMS ?? 0) / 1000.0 }
}

struct LyricCandidate: Codable, Identifiable, Equatable, Sendable {
    let id: String
    let source: String?
    let sourceName: String?
    let from: String?
    let title: String?
    let artist: String?
    let synced: Bool?
    let current: Bool?
    let preview: [String]?
    let hasTranslation: Bool?

    init(
        id: String,
        source: String? = nil,
        sourceName: String? = nil,
        from: String? = nil,
        title: String? = nil,
        artist: String? = nil,
        synced: Bool? = nil,
        current: Bool? = nil,
        preview: [String]? = nil,
        hasTranslation: Bool? = nil
    ) {
        self.id = id
        self.source = source
        self.sourceName = sourceName
        self.from = from
        self.title = title
        self.artist = artist
        self.synced = synced
        self.current = current
        self.preview = preview
        self.hasTranslation = hasTranslation
    }

    enum CodingKeys: String, CodingKey {
        case id, source, sourceName = "source_name", from, title, artist, synced, current, preview
        case sub, hasTranslation = "has_translation"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.id = try c.decode(String.self, forKey: .id)
        self.source = try? c.decodeIfPresent(String.self, forKey: .source)
        self.sourceName = try? c.decodeIfPresent(String.self, forKey: .sourceName)
        self.from = try? c.decodeIfPresent(String.self, forKey: .from)
        self.title = try? c.decodeIfPresent(String.self, forKey: .title)
        self.artist = try? c.decodeIfPresent(String.self, forKey: .artist)
        self.synced = try? c.decodeIfPresent(Bool.self, forKey: .synced)
        self.current = try? c.decodeIfPresent(Bool.self, forKey: .current)
        self.preview = try? c.decodeIfPresent([String].self, forKey: .preview)
        self.hasTranslation = (try? c.decodeIfPresent(Bool.self, forKey: .sub))
            ?? (try? c.decodeIfPresent(Bool.self, forKey: .hasTranslation))
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(id, forKey: .id)
        try c.encodeIfPresent(source, forKey: .source)
        try c.encodeIfPresent(sourceName, forKey: .sourceName)
        try c.encodeIfPresent(from, forKey: .from)
        try c.encodeIfPresent(title, forKey: .title)
        try c.encodeIfPresent(artist, forKey: .artist)
        try c.encodeIfPresent(synced, forKey: .synced)
        try c.encodeIfPresent(current, forKey: .current)
        try c.encodeIfPresent(preview, forKey: .preview)
        try c.encodeIfPresent(hasTranslation, forKey: .hasTranslation)
    }

    var sourceLabel: String {
        if let sourceName, !sourceName.isEmpty { return sourceName }
        if let source, !source.isEmpty { return source }
        if let from, !from.isEmpty { return from }
        return "候选歌词"
    }
}

struct LyricCandidatesResponse: Decodable, Sendable {
    let candidates: [LyricCandidate]
}

struct LyricCandidateVerdict: Decodable, Equatable, Sendable {
    let verdict: String
    let name: String
    let why: String

    enum CodingKeys: String, CodingKey { case verdict, name, why }

    init(verdict: String, name: String = "", why: String = "") {
        self.verdict = verdict
        self.name = name
        self.why = why
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.verdict = (try? c.decodeIfPresent(String.self, forKey: .verdict)) ?? "unsure"
        self.name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? ""
        self.why = (try? c.decodeIfPresent(String.self, forKey: .why)) ?? ""
    }

    var isMismatch: Bool {
        let v = verdict.lowercased()
        return v == "other_song" || v == "wrong" || v == "mismatch" || v == "romaji" || v == "translation_only"
    }
}

struct LyricCandidateCheckResponse: Decodable, Equatable, Sendable {
    let checked: Bool
    let pick: String?
    let note: String?
    let reason: String?
    let verdicts: [String: LyricCandidateVerdict]

    enum CodingKeys: String, CodingKey { case checked, pick, note, reason, verdicts }

    init(checked: Bool, pick: String? = nil, note: String? = nil, reason: String? = nil, verdicts: [String: LyricCandidateVerdict] = [:]) {
        self.checked = checked
        self.pick = pick
        self.note = note
        self.reason = reason
        self.verdicts = verdicts
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.checked = (try? c.decodeIfPresent(Bool.self, forKey: .checked)) ?? false
        let rawPick = try? c.decodeIfPresent(String.self, forKey: .pick)
        self.pick = (rawPick?.isEmpty == false) ? rawPick : nil
        self.note = try? c.decodeIfPresent(String.self, forKey: .note)
        self.reason = try? c.decodeIfPresent(String.self, forKey: .reason)
        self.verdicts = (try? c.decodeIfPresent([String: LyricCandidateVerdict].self, forKey: .verdicts)) ?? [:]
    }
}

struct LyricRubySegment: Equatable, Hashable, Sendable {
    let base: String
    let ruby: String?
}

struct LyricDisplayItem: Identifiable, Equatable, Sendable {
    enum Kind: Equatable, Sendable {
        case line(text: String, translation: String?, isCredit: Bool, duet: Bool, words: [LyricWord])
        case interlude(untilMS: Double)
    }

    let id: Int
    let startMS: Double?
    let endMS: Double?
    let kind: Kind
    let backgroundVocals: [LyricBackgroundVocal]
    let rubySegments: [LyricRubySegment]

    init(
        id: Int,
        startMS: Double?,
        endMS: Double?,
        kind: Kind,
        backgroundVocals: [LyricBackgroundVocal] = [],
        rubySegments: [LyricRubySegment] = []
    ) {
        self.id = id
        self.startMS = startMS
        self.endMS = endMS
        self.kind = kind
        self.backgroundVocals = backgroundVocals
        self.rubySegments = rubySegments
    }

    var hasRuby: Bool {
        rubySegments.contains { $0.ruby != nil }
    }

    var isPlayableLine: Bool {
        if case .line(_, _, let isCredit, _, _) = kind { return !isCredit }
        return false
    }

    var isCredit: Bool {
        if case .line(_, _, let credit, _, _) = kind { return credit }
        return false
    }

    var lineText: String? {
        if case .line(let text, _, _, _, _) = kind { return text }
        return nil
    }

    var lineTranslation: String? {
        if case .line(_, let sub, _, _, _) = kind { return sub }
        return nil
    }

    var isDuet: Bool {
        if case .line(_, _, _, let duet, _) = kind { return duet }
        return false
    }

    var startSeconds: Double? { startMS.map { $0 / 1000.0 } }
}

struct WordMotionState: Equatable, Sendable {
    let progress: Double  // 0...1 horizontal luminous sweep across syllable
    let lift: Double      // 0...1 sustained gentle upward float (never drops back mid-line)
    let glow: Double      // 0...1 long-note (>=1000ms) bell-curve bloom halo & scale swell
}

struct InterludeVisualState: Equatable, Sendable {
    let dotOpacities: [Double]
    let scale: Double
    let leaving: Bool
    let containerOpacity: Double
}

/// Mass-1 spring for lyric row travel, expressed the way SwiftUI's `interpolatingSpring` takes it.
struct LyricSpringSpec: Equatable, Sendable {
    let stiffness: Double
    let damping: Double

    static let velvetSeek = LyricSpringSpec(stiffness: 90, damping: 15)
}

/// Vertical placement of every lyric row in content coordinates; rows of zero height take no spacing.
struct LyricStageLayout: Equatable, Sendable {
    let tops: [CGFloat]
    let heights: [CGFloat]

    init(heights: [CGFloat], spacing: CGFloat) {
        let safeSpacing: CGFloat = (spacing.isFinite && spacing > 0) ? spacing : 0
        let safeHeights: [CGFloat] = heights.map { ($0.isFinite && $0 > 0) ? $0 : 0 }
        var tops: [CGFloat] = []
        tops.reserveCapacity(safeHeights.count)
        var y: CGFloat = 0
        for h in safeHeights {
            tops.append(y)
            if h > 0 { y += h + safeSpacing }
        }
        self.tops = tops
        self.heights = safeHeights
    }

    func center(_ index: Int) -> CGFloat {
        guard tops.indices.contains(index) else { return 0 }
        return tops[index] + heights[index] / 2
    }

    /// Scroll range that keeps the first and last visible rows reachable at the anchor.
    var scrollRange: ClosedRange<CGFloat> {
        let shown = heights.indices.filter { heights[$0] > 0 }
        guard let first = shown.first, let last = shown.last else { return 0...0 }
        return center(first)...max(center(first), center(last))
    }
}

enum LyricModel {
    static let gapMinMS: Double = 4000
    static let gapAfterLineMS: Double = 8000
    static let introMinMS: Double = 4000

    private static let creditRegex = try! NSRegularExpression(
        pattern: #"^\s*(作?词|作?曲|编曲|作詞|編曲|唄|歌|演唱|原唱|制作人?|監製|监制|出品|混音|母带|录音|和声|吉他|贝斯|鼓|键盘|弦乐|vocals?|lyrics?|music|arrange[a-z]*|produc[a-z]*|mix[a-z]*|master[a-z]*|op|sp)\s*[:：]"#,
        options: [.caseInsensitive]
    )

    private static let pureMusicRegex = try! NSRegularExpression(
        pattern: #"^(?:此歌曲为没有填词的纯音乐[，,\s]*请(?:您)?欣赏|纯音乐[，,\s]*(?:请欣赏|无歌词)?|純音樂[，,\s]*(?:請欣賞|無歌詞)?|instrumental(?:\s+only)?)$"#,
        options: [.caseInsensitive]
    )

    private static let inlineRubyRegex = try! NSRegularExpression(
        pattern: #"([\p{Han}々〆ヶ]+)[（(]([\p{Hiragana}\p{Katakana}ー]{1,12})[)）]"#,
        options: []
    )

    private static let richRubyRegex = try! NSRegularExpression(
        pattern: #"\{([^|{}]+)\|([^{}]+)\}|([\p{Han}々〆ヶ]+)(?:[（(]([\p{Hiragana}\p{Katakana}ー]{1,12})[)）]|《([\p{Hiragana}\p{Katakana}ー]{1,12})》)"#,
        options: []
    )

    /// Extracts structured Furigana/Ruby segments (e.g. `明日(あした)`, `光《ひかり》`, `{花束|はなたば}`)
    /// while also returning clean base text for search, sharing, and word-timing matching.
    static func parseRuby(_ text: String) -> (plain: String, segments: [LyricRubySegment]) {
        let ns = text as NSString
        let fullRange = NSRange(location: 0, length: ns.length)
        let matches = richRubyRegex.matches(in: text, range: fullRange)
        guard !matches.isEmpty else {
            return (text, [])
        }
        var plain = ""
        var segments: [LyricRubySegment] = []
        var cursor = 0
        for match in matches {
            let mRange = match.range
            if mRange.location > cursor {
                let prefix = ns.substring(with: NSRange(location: cursor, length: mRange.location - cursor))
                if !prefix.isEmpty {
                    plain += prefix
                    segments.append(LyricRubySegment(base: prefix, ruby: nil))
                }
            }
            let base: String
            let ruby: String
            if match.range(at: 1).location != NSNotFound, match.range(at: 2).location != NSNotFound {
                base = ns.substring(with: match.range(at: 1))
                ruby = ns.substring(with: match.range(at: 2))
            } else if match.range(at: 3).location != NSNotFound {
                base = ns.substring(with: match.range(at: 3))
                if match.range(at: 4).location != NSNotFound {
                    ruby = ns.substring(with: match.range(at: 4))
                } else if match.range(at: 5).location != NSNotFound {
                    ruby = ns.substring(with: match.range(at: 5))
                } else {
                    ruby = ""
                }
            } else {
                cursor = mRange.location + mRange.length
                continue
            }
            plain += base
            segments.append(LyricRubySegment(base: base, ruby: ruby.isEmpty ? nil : ruby))
            cursor = mRange.location + mRange.length
        }
        if cursor < ns.length {
            let tail = ns.substring(from: cursor)
            if !tail.isEmpty {
                plain += tail
                segments.append(LyricRubySegment(base: tail, ruby: nil))
            }
        }
        return (plain, segments)
    }

    static func isCreditLine(_ text: String) -> Bool {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        let range = NSRange(trimmed.startIndex..., in: trimmed)
        return creditRegex.firstMatch(in: trimmed, range: range) != nil
    }

    static func isPureMusicLine(_ text: String) -> Bool {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        let range = NSRange(trimmed.startIndex..., in: trimmed)
        return pureMusicRegex.firstMatch(in: trimmed, range: range) != nil
    }

    static func stripRubyIfHeavy(_ texts: [String]) -> Bool {
        var count = 0
        for text in texts {
            let range = NSRange(text.startIndex..., in: text)
            count += inlineRubyRegex.numberOfMatches(in: text, range: range)
            if count >= 3 { return true }
        }
        return false
    }

    static func stripRuby(_ text: String) -> String {
        let range = NSRange(text.startIndex..., in: text)
        return inlineRubyRegex.stringByReplacingMatches(in: text, range: range, withTemplate: "$1")
    }

    static func buildItems(from document: LyricsDocument?) -> [LyricDisplayItem] {
        guard let document, !document.isHidden else { return [] }
        let rawLines = document.lines
        guard !rawLines.isEmpty else { return [] }

        let meaningful = rawLines.map { $0.text.trimmingCharacters(in: .whitespacesAndNewlines) }.filter { !$0.isEmpty }
        if meaningful.isEmpty || meaningful.allSatisfy({ isPureMusicLine($0) }) { return [] }

        let shouldStripRuby = stripRubyIfHeavy(meaningful)
        var items: [LyricDisplayItem] = []
        var nextID = 0

        func nextSungMS(after index: Int) -> Double? {
            guard index + 1 < rawLines.count else { return nil }
            for j in (index + 1)..<rawLines.count {
                let candidate = rawLines[j]
                let trimmed = candidate.text.trimmingCharacters(in: .whitespacesAndNewlines)
                if !trimmed.isEmpty,
                   !isPureMusicLine(trimmed),
                   !(j < 8 && isCreditLine(trimmed)),
                   let t = candidate.t, t.isFinite {
                    return t
                }
            }
            return nil
        }

        for (index, raw) in rawLines.enumerated() {
            let trimmed = raw.text.trimmingCharacters(in: .whitespacesAndNewlines)
            let startMS = (document.synced && raw.t?.isFinite == true) ? raw.t : nil
            if trimmed.isEmpty {
                if let startMS, let until = nextSungMS(after: index), until - startMS >= gapMinMS {
                    if case .interlude = items.last?.kind { continue }
                    items.append(LyricDisplayItem(id: nextID, startMS: startMS, endMS: until, kind: .interlude(untilMS: until)))
                    nextID += 1
                }
                continue
            }
            if isPureMusicLine(trimmed) { continue }

            let parsedRuby = parseRuby(trimmed)
            let hasExtractedRuby = !parsedRuby.segments.isEmpty
            let cleaned = (shouldStripRuby || hasExtractedRuby) ? parsedRuby.plain : trimmed
            let credit = index < 8 && isCreditLine(cleaned)
            let rubySegments = credit ? [] : parsedRuby.segments
            let sub = raw.sub?.trimmingCharacters(in: .whitespacesAndNewlines)
            let validWords: [LyricWord] = {
                guard startMS != nil, !credit, let rawW = raw.w, rawW.count >= 2 else { return [] }
                let normalizedWords: [LyricWord] = (shouldStripRuby || hasExtractedRuby)
                    ? rawW.map { LyricWord(offsetMS: $0.offsetMS, durationMS: $0.durationMS, text: parseRuby($0.text).plain) }
                    : rawW
                let joinedCompact = normalizedWords.map(\.text).joined().filter { !$0.isWhitespace }
                let cleanedCompact = cleaned.filter { !$0.isWhitespace }
                return (!joinedCompact.isEmpty && joinedCompact == cleanedCompact) ? normalizedWords : []
            }()
            let cleanedBG: [LyricBackgroundVocal] = {
                guard !credit, let rawBG = raw.bg, !rawBG.isEmpty else { return [] }
                return rawBG.compactMap { b in
                    let bTrim = b.text.trimmingCharacters(in: .whitespacesAndNewlines)
                    guard !bTrim.isEmpty else { return nil }
                    let bClean = shouldStripRuby ? stripRuby(bTrim) : bTrim
                    let bt = (document.synced && b.t?.isFinite == true) ? b.t : nil
                    let bd = (bt != nil && (b.d ?? 0) > 0) ? b.d : nil
                    let bSub = b.sub?.trimmingCharacters(in: .whitespacesAndNewlines)
                    let bWords: [LyricWord]? = {
                        guard bt != nil, let bw = b.w, bw.count >= 2 else { return nil }
                        let normBW: [LyricWord] = shouldStripRuby
                            ? bw.map { LyricWord(offsetMS: $0.offsetMS, durationMS: $0.durationMS, text: stripRuby($0.text)) }
                            : bw
                        let joinedCompact = normBW.map(\.text).joined().filter { !$0.isWhitespace }
                        let cleanCompact = bClean.filter { !$0.isWhitespace }
                        return (!joinedCompact.isEmpty && joinedCompact == cleanCompact) ? normBW : nil
                    }()
                    return LyricBackgroundVocal(
                        t: bt,
                        text: bClean,
                        sub: bSub?.isEmpty == false ? bSub : nil,
                        d: bd,
                        w: bWords
                    )
                }
            }()
            var computedEndMS: Double? = nil
            if let startMS {
                if let d = raw.d, d.isFinite, d > 0 {
                    computedEndMS = startMS + d
                } else if let last = validWords.last {
                    computedEndMS = startMS + last.offsetMS + last.durationMS
                }
                for bg in cleanedBG {
                    if let bgEnd = bg.endMS {
                        computedEndMS = max(computedEndMS ?? bgEnd, bgEnd)
                    }
                }
            }
            items.append(LyricDisplayItem(
                id: nextID,
                startMS: startMS,
                endMS: computedEndMS,
                kind: .line(text: cleaned, translation: sub?.isEmpty == false ? sub : nil, isCredit: credit, duet: raw.duet == true, words: validWords),
                backgroundVocals: cleanedBG,
                rubySegments: rubySegments
            ))
            nextID += 1

            if !credit, let computedEndMS, let until = nextSungMS(after: index), until - computedEndMS >= gapAfterLineMS {
                items.append(LyricDisplayItem(id: nextID, startMS: computedEndMS, endMS: until, kind: .interlude(untilMS: until)))
                nextID += 1
            }
        }

        if document.synced,
           let firstPlayableIdx = items.firstIndex(where: \.isPlayableLine),
           let firstStart = items[firstPlayableIdx].startMS {
            let leadingItems = items[..<firstPlayableIdx]
            let hasLeadingInterlude = leadingItems.contains {
                if case .interlude = $0.kind { return true }
                return false
            }
            let leadingCreditEndMS = leadingItems
                .filter(\.isCredit)
                .compactMap { $0.endMS ?? $0.startMS }
                .max()
            let introStartMS = leadingCreditEndMS ?? 0
            if !hasLeadingInterlude, firstStart - introStartMS >= introMinMS {
                items.insert(
                    LyricDisplayItem(id: -1, startMS: introStartMS, endMS: firstStart, kind: .interlude(untilMS: firstStart)),
                    at: firstPlayableIdx
                )
            }
        }
        return items
    }

    static func activeIndex(in items: [LyricDisplayItem], atSeconds seconds: Double, offsetSeconds: Double) -> Int? {
        activeIndices(in: items, atSeconds: seconds, offsetSeconds: offsetSeconds, leadMS: 60).primary
    }

    /// 1:1 port of Hakoniwa's concurrent overlapping vocal/duet resolver:
    /// `primary` drives the scroll focal anchor & depth-of-field center; `active` also keeps up to 4 preceding lines
    /// crisp while their vocal or background-harmony tail is still finishing.
    static func activeIndices(
        in items: [LyricDisplayItem],
        atSeconds seconds: Double,
        offsetSeconds: Double,
        leadMS: Double = 60
    ) -> (primary: Int?, active: Set<Int>) {
        guard seconds.isFinite, offsetSeconds.isFinite, leadMS.isFinite else { return (nil, []) }
        let ms = (seconds + offsetSeconds) * 1000.0
        guard ms.isFinite else { return (nil, []) }
        var primary: Int?
        var bestStart = -Double.infinity
        for (index, item) in items.enumerated() {
            guard !item.isCredit, let start = item.startMS, start.isFinite else { continue }
            if start <= ms + leadMS, start >= bestStart {
                bestStart = start
                primary = index
            }
        }
        guard let primary else { return (nil, []) }
        var set: Set<Int> = [primary]
        let lower = max(0, primary - 4)
        for i in lower..<primary {
            let it = items[i]
            guard it.isPlayableLine, let start = it.startMS, start.isFinite, start <= ms + leadMS else { continue }
            if let end = it.endMS, end.isFinite, ms < end - 40 {
                set.insert(i)
            }
        }
        return (primary, set)
    }

    private static func containsCJK(_ text: String) -> Bool {
        for scalar in text.unicodeScalars {
            switch scalar.value {
            case 0x3040...0x30FF, 0x3400...0x9FFF, 0xF900...0xFAFF, 0xAC00...0xD7AF:
                return true
            default:
                continue
            }
        }
        return false
    }

    /// 1:1 port of Hakoniwa `shouldEmphasizeWord`: triggers long-note bloom halo only for sustained notes >= 1000ms.
    static func shouldEmphasizeWord(_ word: LyricWord) -> Bool {
        guard word.durationMS >= 1000 else { return false }
        let trimmed = word.text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        if containsCJK(trimmed) { return trimmed.count <= 6 }
        if trimmed.rangeOfCharacter(from: .whitespacesAndNewlines) != nil { return false }
        return trimmed.count <= 12
    }

    /// 1:1 port of Hakoniwa `wordMotion`: silky horizontal sweep + sustained gentle lift (>=1000ms, never drops mid-line) + long-note bloom.
    static func wordMotion(
        words: [LyricWord],
        lineStartMS: Double,
        nowMS: Double,
        leadMS: Double = 35
    ) -> [WordMotionState] {
        guard !words.isEmpty else { return [] }
        guard lineStartMS.isFinite, nowMS.isFinite, leadMS.isFinite else {
            return Array(repeating: WordMotionState(progress: 0, lift: 0, glow: 0), count: words.count)
        }
        let adjusted = nowMS + leadMS
        return words.map { w in
            let off = w.offsetMS.isFinite ? max(0, w.offsetMS) : 0
            let dur = w.durationMS.isFinite ? w.durationMS : 60
            let elapsed = adjusted - lineStartMS - off
            let p = min(1, max(0, elapsed / max(60, dur)))
            let fp = min(1, max(0, elapsed / max(1000, dur)))
            let lift = fp <= 0 ? 0 : 1 - pow(1 - fp, 2.6)
            let glow: Double = (shouldEmphasizeWord(w) && p > 0.02 && p < 0.99)
                ? pow(sin(.pi * p), 0.9)
                : 0
            return WordMotionState(progress: p, lift: lift, glow: glow)
        }
    }

    /// 1:1 port of Hakoniwa `interludeState`: sequential 3-dot fill + slow breath + 650ms 2-phase inhale swell (1.13x) -> shrink exit (0.56x).
    static func interludeState(startMS: Double, untilMS: Double, nowMS: Double) -> InterludeVisualState {
        guard startMS.isFinite, untilMS.isFinite, nowMS.isFinite else {
            return InterludeVisualState(dotOpacities: [0.25, 0.25, 0.25], scale: 1.0, leaving: false, containerOpacity: 0)
        }
        let total = max(1, untilMS - startMS)
        let remain = untilMS - nowMS
        let leaveWindow = min(650, total * 0.25)
        let bodySpan = max(1, total - leaveWindow)
        let bodyP = min(1, max(0, (nowMS - startMS) / bodySpan))
        let dotOpacities = (0..<3).map { n in
            0.25 + 0.75 * min(1, max(0, bodyP * 3.0 - Double(n)))
        }
        if remain <= 0 {
            return InterludeVisualState(dotOpacities: [1, 1, 1], scale: 0.56, leaving: true, containerOpacity: 0)
        }
        if remain < leaveWindow {
            let lp = min(1, max(0, 1 - remain / leaveWindow))
            if lp < 0.34 {
                let u = lp / 0.34
                let swell = 1 + 0.13 * sin((u * .pi) / 2)
                return InterludeVisualState(dotOpacities: [1, 1, 1], scale: swell, leaving: false, containerOpacity: 1)
            }
            let v = (lp - 0.34) / 0.66
            let eased = 1 - pow(1 - v, 2.2)
            let shrink = 1.13 - (1.13 - 0.56) * eased
            return InterludeVisualState(dotOpacities: [1, 1, 1], scale: shrink, leaving: true, containerOpacity: max(0, 1 - eased))
        }
        let breath = 1 + 0.04 * (1 - cos(((nowMS - startMS) / 1400.0) * .pi))
        return InterludeVisualState(dotOpacities: dotOpacities, scale: breath, leaving: false, containerOpacity: 1)
    }

    /// Hakoniwa `getPosYSpringPolicy`: tempo-adaptive near-critical damping for verses, velvet spring for seeks and interludes.
    static func posYSpringPolicy(isSeeking: Bool = false, isInterlude: Bool = false, intervalMS: Double? = nil) -> LyricSpringSpec {
        guard !isSeeking, !isInterlude, let intervalMS, intervalMS.isFinite, intervalMS > 0 else {
            return .velvetSeek
        }
        let clamped = min(800, max(100, intervalMS))
        let ratio = pow(1 - (clamped - 100) / 700.0, 0.2)
        let stiffness = 170 + ratio * 50
        return LyricSpringSpec(stiffness: stiffness, damping: sqrt(stiffness) * 2.2)
    }

    /// 1:1 port of Hakoniwa `computeStaggerDelays`: focal & past rows start at 0ms; visible upcoming rows cascade 45ms (/= 1.05).
    static func computeStaggerDelays(
        rowCount: Int,
        focalIndex: Int,
        visibleFrom: Int = 0,
        disableStagger: Bool = false
    ) -> [Double] {
        guard rowCount > 0 else { return [] }
        if disableStagger { return Array(repeating: 0, count: rowCount) }
        var out = Array(repeating: 0.0, count: rowCount)
        var delayMS = 0.0
        var stepMS = 45.0
        let pivot = max(0, focalIndex)
        if pivot + 1 < rowCount {
            for i in (pivot + 1)..<rowCount {
                if i >= visibleFrom {
                    delayMS += stepMS
                    stepMS /= 1.05
                }
                out[i] = min(380, delayMS) / 1000.0
            }
        }
        return out
    }
}
