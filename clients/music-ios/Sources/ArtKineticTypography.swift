import Foundation

enum ArtPhraseSplitter {
    private static let cjkRegex = try! NSRegularExpression(pattern: #"[\p{Han}\p{Hiragana}\p{Katakana}]"#)

    static func containsCJK(_ text: String) -> Bool {
        cjkRegex.firstMatch(in: text, range: NSRange(text.startIndex..., in: text)) != nil
    }
}
