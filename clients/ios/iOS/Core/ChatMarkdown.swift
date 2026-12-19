import Foundation
import SwiftUI
import UIKit

enum ChatInlineMediaKind: String, Equatable {
    case image
    case audio
    case video
    case file
    case externalImage
}

enum ChatMarkdownBlock: Identifiable, Equatable {
    case heading(id: Int, level: Int, text: String)
    case paragraph(id: Int, text: String)
    case code(id: Int, language: String, content: String)
    case table(id: Int, headers: [String], rows: [[String]])
    case quote(id: Int, text: String)
    case media(id: Int, kind: ChatInlineMediaKind, target: String, label: String)

    var id: Int {
        switch self {
        case let .heading(id, _, _), let .paragraph(id, _), let .code(id, _, _), let .table(id, _, _), let .quote(id, _), let .media(id, _, _, _):
            return id
        }
    }
}

/// 块级 Markdown 解析与渲染：独立代码块（可横滑+复制）、表格、引用与正文清晰分层，内置 NSCache 消除重复正则重排。
enum ChatMarkdown {
    private final class BlockBox: NSObject {
        let blocks: [ChatMarkdownBlock]
        init(_ blocks: [ChatMarkdownBlock]) { self.blocks = blocks }
    }
    private final class AttrBox: NSObject {
        let attr: AttributedString
        init(_ attr: AttributedString) { self.attr = attr }
    }

    private static let blockCache: NSCache<NSString, BlockBox> = {
        let c = NSCache<NSString, BlockBox>()
        c.countLimit = 256
        return c
    }()
    private static let attrCache: NSCache<NSString, AttrBox> = {
        let c = NSCache<NSString, AttrBox>()
        c.countLimit = 512
        return c
    }()

    struct Interaction {
        let slug: String
        let title: String
    }

    // 正文只决定位置。能运行什么由同一回复中的 page 回执决定，每个只挂一次。
    static func interactions(_ text: String, matching slugs: Set<String>) -> [Int: Interaction] {
        guard !slugs.isEmpty, text.contains("hakoniwa://creation/") else { return [:] }
        var remaining = slugs
        var positions: [Int: Interaction] = [:]
        for case let .paragraph(id, line) in parseBlocks(text) {
            guard let link = line.wholeMatch(of: #/\[([^\[\]\n]+)\]\(hakoniwa://creation/([A-Za-z0-9_.-]{1,100})\)/#),
                  let slug = remaining.remove(String(link.2)) else { continue }
            positions[id] = Interaction(slug: slug, title: String(link.1))
        }
        return positions
    }

    static func parseBlocks(_ raw: String, cacheable: Bool = true) -> [ChatMarkdownBlock] {
        if cacheable, let hit = blockCache.object(forKey: raw as NSString) {
            return hit.blocks
        }
        let lines = raw.components(separatedBy: "\n")
        var blocks: [ChatMarkdownBlock] = []
        var idx = 0
        var nextID = 0
        var paraBuf: [String] = []

        func flushPara() {
            let joined = paraBuf.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            paraBuf.removeAll(keepingCapacity: true)
            if !joined.isEmpty {
                blocks.append(.paragraph(id: nextID, text: joined))
                nextID += 1
            }
        }

        while idx < lines.count {
            let line = lines[idx]
            let trimmed = line.trimmingCharacters(in: .whitespaces)

            // 1. 代码块
            if trimmed.hasPrefix("```") || trimmed.hasPrefix("~~~") {
                flushPara()
                let fence = String(trimmed.prefix { $0 == trimmed.first })
                let lang = String(trimmed.dropFirst(fence.count)).trimmingCharacters(in: .whitespaces)
                var codeLines: [String] = []
                idx += 1
                while idx < lines.count {
                    if lines[idx].trimmingCharacters(in: .whitespaces).hasPrefix(fence) {
                        idx += 1
                        break
                    }
                    codeLines.append(lines[idx])
                    idx += 1
                }
                blocks.append(.code(id: nextID, language: lang, content: codeLines.joined(separator: "\n")))
                nextID += 1
                continue
            }

            // 2. Markdown 表格（header + |---| 分隔行）
            if trimmed.contains("|"), idx + 1 < lines.count, isTableSeparator(lines[idx + 1]) {
                flushPara()
                let headers = splitTableRow(line)
                idx += 2
                var rows: [[String]] = []
                while idx < lines.count {
                    let rowLine = lines[idx].trimmingCharacters(in: .whitespaces)
                    if rowLine.isEmpty || !rowLine.contains("|") { break }
                    rows.append(splitTableRow(rowLine))
                    idx += 1
                }
                blocks.append(.table(id: nextID, headers: headers, rows: rows))
                nextID += 1
                continue
            }

            // 3. 标题行
            if let range = trimmed.range(of: #"^#{1,6}\s+"#, options: .regularExpression) {
                flushPara()
                let hashes = trimmed[range].filter { $0 == "#" }.count
                let content = String(trimmed[range.upperBound...])
                blocks.append(.heading(id: nextID, level: hashes, text: content))
                nextID += 1
                idx += 1
                continue
            }

            // 4. 引用行
            if trimmed.hasPrefix("> ") {
                flushPara()
                var qLines: [String] = []
                while idx < lines.count {
                    let t = lines[idx].trimmingCharacters(in: .whitespaces)
                    if t.hasPrefix("> ") {
                        qLines.append(String(t.dropFirst(2)))
                        idx += 1
                    } else if t == ">" {
                        qLines.append("")
                        idx += 1
                    } else {
                        break
                    }
                }
                blocks.append(.quote(id: nextID, text: qLines.joined(separator: "\n")))
                nextID += 1
                continue
            }

            // 空行切段
            if trimmed.isEmpty {
                flushPara()
                idx += 1
                continue
            }

            if paraBuf.isEmpty && (line.hasPrefix("    ") || line.hasPrefix("\t")) {
                blocks.append(.code(id: nextID, language: "", content: String(line.dropFirst(line.hasPrefix("\t") ? 1 : 4))))
                nextID += 1
                idx += 1
                continue
            }

            // 5. Markdown 内嵌媒体：![说明](地址) 或指向箱庭自有文件/画作的 [文件名](/api/...)
            let mediaSegments = extractMediaSegments(from: line)
            if !mediaSegments.isEmpty {
                flushPara()
                for seg in mediaSegments {
                    switch seg {
                    case let .text(txt):
                        let clean = txt.trimmingCharacters(in: .whitespacesAndNewlines)
                        if !clean.isEmpty {
                            blocks.append(.paragraph(id: nextID, text: clean))
                            nextID += 1
                        }
                    case let .media(kind, target, label):
                        blocks.append(.media(id: nextID, kind: kind, target: target, label: label))
                        nextID += 1
                    }
                }
                idx += 1
                continue
            }

            paraBuf.append(line)
            idx += 1
        }
        flushPara()
        if cacheable {
            blockCache.setObject(BlockBox(blocks), forKey: raw as NSString)
        }
        return blocks
    }

    static func render(_ raw: String, cacheable: Bool = true) -> AttributedString {
        if cacheable, let hit = attrCache.object(forKey: raw as NSString) {
            return hit.attr
        }
        let lines = raw.components(separatedBy: "\n")
        var out = AttributedString()
        var inCodeBlock = false
        var firstEmitted = false

        for line in lines {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.hasPrefix("```") {
                inCodeBlock.toggle()
                continue
            }
            if firstEmitted { out += AttributedString("\n") }
            firstEmitted = true
            if inCodeBlock {
                out += AttributedString(line)
            } else if let headingRange = line.range(of: #"^\s*#{1,6}\s+"#, options: .regularExpression) {
                let headingBody = String(line[headingRange.upperBound...])
                var heading = renderInline(headingBody)
                heading.inlinePresentationIntent = .stronglyEmphasized
                out += heading
            } else {
                out += renderInline(line)
            }
        }
        if cacheable {
            attrCache.setObject(AttrBox(out), forKey: raw as NSString)
        }
        return out
    }

    static func renderInline(_ line: String) -> AttributedString {
        var text = line
        if let marker = text.range(of: #"^\s*[-*+]\s+"#, options: .regularExpression) {
            let indent = String(text[marker].prefix { $0 == " " || $0 == "\t" })
            text.replaceSubrange(marker, with: indent + "• ")
        }
        let options = AttributedString.MarkdownParsingOptions(
            interpretedSyntax: .inlineOnlyPreservingWhitespace,
            failurePolicy: .returnPartiallyParsedIfPossible
        )
        return (try? AttributedString(markdown: text, options: options)) ?? AttributedString(text)
    }

    private enum LineSegment {
        case text(String)
        case media(ChatInlineMediaKind, String, String)
    }

    private static let mdTokenRegex: NSRegularExpression? = try? NSRegularExpression(
        pattern: #"(!?)\[([^\]\n]*)\]\(\s*(<[^<>\n]+>|(?:[^()\s]|\([^()\n]*\))+)(?:\s+(?:"[^"\n]*"|'[^'\n]*'))?\s*\)"#
    )

    private static let bareOwnMediaRegex: NSRegularExpression? = try? NSRegularExpression(
        pattern: #"<(?:https?://(?:alife|hakoniwa)\.example\.com)?(/api/(?:nijika/drawings/\d+/image|atelier/images/\d+/image|gallery/media/\d+/(?:image|thumb)))>|(?<![A-Za-z0-9_/:.-])(?:https?://(?:alife|hakoniwa)\.example\.com)?(/api/(?:nijika/drawings/\d+/image|atelier/images/\d+/image|gallery/media/\d+/(?:image|thumb)))(?![A-Za-z0-9_/-])|(?<![A-Za-z0-9_/:.-])(?:https?://(?:alife|hakoniwa)\.example\.com)(/api/chat/files/[A-Za-z0-9_-]+)(?![A-Za-z0-9_/-])"#,
        options: [.caseInsensitive]
    )

    private static func extractBareOwnMedia(from text: String) -> [LineSegment] {
        guard text.contains("/api/"), !text.contains("`"), let bareRegex = bareOwnMediaRegex else {
            return [.text(text)]
        }
        let ns = text as NSString
        let matches = bareRegex.matches(in: text, range: NSRange(location: 0, length: ns.length))
        guard !matches.isEmpty else { return [.text(text)] }

        var out: [LineSegment] = []
        var cursor = 0
        for m in matches {
            let r1 = m.range(at: 1)
            let r2 = m.range(at: 2)
            let r3 = m.range(at: 3)
            let apiPath: String
            let kind: ChatInlineMediaKind
            if r1.location != NSNotFound {
                apiPath = ns.substring(with: r1)
                kind = .image
            } else if r2.location != NSNotFound {
                apiPath = ns.substring(with: r2)
                kind = .image
            } else {
                apiPath = ns.substring(with: r3)
                kind = .file
            }
            if m.range.location > cursor {
                out.append(.text(ns.substring(with: NSRange(location: cursor, length: m.range.location - cursor))))
            }
            out.append(.media(kind, apiPath, kind == .image ? "图片" : (apiPath as NSString).lastPathComponent))
            cursor = m.range.location + m.range.length
        }
        if cursor < ns.length {
            out.append(.text(ns.substring(from: cursor)))
        }
        return out
    }

    private static func extractMediaSegments(from line: String) -> [LineSegment] {
        guard line.contains("![") || line.contains("/api/") else { return [] }
        let ns = line as NSString
        let matches = mdTokenRegex?.matches(in: line, range: NSRange(location: 0, length: ns.length)) ?? []
        if matches.isEmpty {
            let bare = extractBareOwnMedia(from: line)
            let hasMedia = bare.contains { if case .media = $0 { return true }; return false }
            return hasMedia ? bare : []
        }

        var segments: [LineSegment] = []
        var cursor = 0
        var foundMedia = false

        for m in matches {
            let isBang = ns.substring(with: m.range(at: 1)) == "!"
            let alt = ns.substring(with: m.range(at: 2)).trimmingCharacters(in: .whitespacesAndNewlines)
            var rawTarget = ns.substring(with: m.range(at: 3)).trimmingCharacters(in: .whitespacesAndNewlines)
            if rawTarget.hasPrefix("<") && rawTarget.hasSuffix(">") && rawTarget.count >= 2 {
                rawTarget = String(rawTarget.dropFirst().dropLast()).trimmingCharacters(in: .whitespaces)
            }
            guard let kind = classifyInlineMedia(isImageSyntax: isBang, label: alt, target: rawTarget) else {
                continue
            }
            foundMedia = true
            if m.range.location > cursor {
                let prefix = ns.substring(with: NSRange(location: cursor, length: m.range.location - cursor))
                segments.append(contentsOf: extractBareOwnMedia(from: prefix))
            }
            let normalizedTarget = stripOwnOriginIfNeeded(rawTarget)
            let fallbackName = (normalizedTarget as NSString).lastPathComponent
            segments.append(.media(kind, normalizedTarget, alt.isEmpty ? fallbackName : alt))
            cursor = m.range.location + m.range.length
        }

        if cursor < ns.length {
            let suffix = ns.substring(from: cursor)
            let tailSegs = extractBareOwnMedia(from: suffix)
            if tailSegs.contains(where: { if case .media = $0 { return true }; return false }) {
                foundMedia = true
            }
            if foundMedia {
                if cursor == 0 {
                    segments = tailSegs
                } else {
                    segments.append(contentsOf: tailSegs)
                }
            }
        }

        return foundMedia ? segments : []
    }

    private static func stripOwnOriginIfNeeded(_ target: String) -> String {
        guard let url = URL(string: target),
              let host = url.host?.lowercased(),
              (host == "hakoniwa.example.com" || host == "hakoniwa.example.com"),
              url.path.hasPrefix("/api/"),
              !url.path.contains("..") else {
            return target
        }
        if let q = url.query, !q.isEmpty {
            return "\(url.path)?\(q)"
        }
        return url.path
    }

    private static func classifyInlineMedia(isImageSyntax: Bool, label: String, target: String) -> ChatInlineMediaKind? {
        let cleanTarget = stripOwnOriginIfNeeded(target)
        let lowTarget = cleanTarget.lowercased()
        let isOwnAPI = !lowTarget.contains("..") && (lowTarget.hasPrefix("/api/") || lowTarget.hasPrefix("api/"))
        let ext = ((label as NSString).pathExtension.isEmpty ? (cleanTarget as NSString).pathExtension : (label as NSString).pathExtension).lowercased()

        if isImageSyntax {
            if isOwnAPI {
                if ["mp4", "mov", "m4v", "webm"].contains(ext) { return .video }
                if ["mp3", "wav", "m4a", "aac", "ogg", "opus", "flac", "caf"].contains(ext) { return .audio }
                return .image
            }
            if lowTarget.hasPrefix("https://") || lowTarget.hasPrefix("http://") {
                return .externalImage
            }
            return nil
        }

        // 普通链接 [说明](/api/...)：仅对箱庭自有媒体/文件路由内联成播放器或附件卡，普通网页超链接保持原样
        guard isOwnAPI else { return nil }
        if ["mp3", "wav", "m4a", "aac", "ogg", "opus", "flac", "caf"].contains(ext) { return .audio }
        if ["mp4", "mov", "m4v", "webm"].contains(ext) || lowTarget.contains("/api/cinema/stream/") { return .video }
        if ["png", "jpg", "jpeg", "webp", "gif", "heic", "heif"].contains(ext)
            || lowTarget.contains("/nijika/drawings/")
            || lowTarget.contains("/atelier/images/")
            || lowTarget.contains("/gallery/media/") {
            return .image
        }
        if lowTarget.contains("/api/chat/files/") {
            return .file
        }
        return nil
    }

    private static func isTableSeparator(_ line: String) -> Bool {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        guard trimmed.contains("|") && trimmed.contains("-") else { return false }
        let allowed = CharacterSet(charactersIn: "|:- \t")
        return trimmed.unicodeScalars.allSatisfy { allowed.contains($0) }
    }

    private static func splitTableRow(_ line: String) -> [String] {
        var s = line.trimmingCharacters(in: .whitespaces)
        if s.hasPrefix("|") { s.removeFirst() }
        if s.hasSuffix("|") { s.removeLast() }
        return s.components(separatedBy: "|").map { $0.trimmingCharacters(in: .whitespaces) }
    }
}

/// 块级 Markdown 视图：支持独立代码块复制、横向表格与正文行距（流式输出时仅末尾未封口块动态解析，已闭合块直接走缓存）。
struct ChatMarkdownView: View {
    @Environment(\.hkPalette) private var palette
    let text: String
    var textColor: Color? = nil
    var isStreaming: Bool = false
    var interactions: [Int: ChatMarkdown.Interaction] = [:]

    var body: some View {
        let blocks = ChatMarkdown.parseBlocks(text, cacheable: !isStreaming)
        let lastID = blocks.last?.id
        VStack(alignment: .leading, spacing: 10) {
            ForEach(blocks) { block in
                let cacheBlock = !isStreaming || (block.id != lastID)
                switch block {
                case let .heading(_, level, content):
                    Text(ChatMarkdown.renderInline(content))
                        .hkFont(level <= 2 ? 18 : 16.5, .semibold)
                        .kerning(-0.2)
                        .foregroundStyle(textColor ?? palette.inkPrimary)
                case let .paragraph(id, content):
                    if let interaction = interactions[id] {
                        ChatInlineKit(slug: interaction.slug, caption: interaction.title)
                            .id(interaction.slug)
                    } else {
                        Text(ChatMarkdown.render(content, cacheable: cacheBlock))
                            .hkFont(16.5)
                            .lineSpacing(5)
                            .foregroundStyle(textColor ?? palette.inkPrimary)
                            .tint(palette.accentText)
                    }
                case let .quote(_, content):
                    Text(ChatMarkdown.render(content, cacheable: cacheBlock))
                        .hkFont(15)
                        .lineSpacing(4)
                        .foregroundStyle(palette.inkSecondary)
                        .padding(.leading, 12)
                        .overlay(alignment: .leading) {
                            Rectangle().fill(palette.divider).frame(width: 2.5)
                        }
                case let .code(_, lang, content):
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Text(lang.isEmpty ? "代码" : lang)
                                .hkFont(11.5, .medium, mono: true)
                                .foregroundStyle(palette.inkMuted)
                            Spacer()
                            Button {
                                UIPasteboard.general.string = content
                            } label: {
                                Label("复制", systemImage: "doc.on.doc")
                                    .hkFont(11.5, .medium)
                                    .foregroundStyle(palette.inkSecondary)
                            }
                            .buttonStyle(.plain)
                        }
                        ScrollView(.horizontal, showsIndicators: false) {
                            Text(content)
                                .font(.system(size: 13, weight: .regular, design: .monospaced))
                                .foregroundStyle(palette.inkPrimary)
                        }
                    }
                    .padding(12)
                    .background(palette.surface, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .strokeBorder(palette.divider, lineWidth: 0.75)
                    )
                case let .table(_, headers, rows):
                    ScrollView(.horizontal, showsIndicators: false) {
                        VStack(alignment: .leading, spacing: 0) {
                            HStack(spacing: 12) {
                                ForEach(Array(headers.enumerated()), id: \.offset) { _, h in
                                    Text(ChatMarkdown.renderInline(h))
                                        .hkFont(13, .semibold)
                                        .foregroundStyle(palette.inkPrimary)
                                        .frame(minWidth: 72, alignment: .leading)
                                }
                            }
                            .padding(.vertical, 8)
                            .padding(.horizontal, 10)
                            .background(palette.surfaceMuted)

                            ForEach(Array(rows.enumerated()), id: \.offset) { rIdx, row in
                                if rIdx > 0 { SpaceThinRule() }
                                HStack(spacing: 12) {
                                    ForEach(Array(row.enumerated()), id: \.offset) { _, cell in
                                        Text(ChatMarkdown.renderInline(cell))
                                            .hkFont(13)
                                            .foregroundStyle(palette.inkSecondary)
                                            .frame(minWidth: 72, alignment: .leading)
                                    }
                                }
                                .padding(.vertical, 7)
                                .padding(.horizontal, 10)
                            }
                        }
                        .background(palette.surface, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 10, style: .continuous)
                                .strokeBorder(palette.divider, lineWidth: 0.75)
                        )
                    }
                case let .media(_, kind, target, label):
                    HakoniwaInlineMediaBlockView(kind: kind, target: target, label: label)
                }
            }
        }
    }
}
