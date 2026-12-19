import Foundation

struct ReaderTTSSentence: Equatable, Identifiable, Sendable {
    var id: Int
    var pIdx: Int
    var start: Int
    var end: Int
    var text: String
    var spokenText: String
    var isDialogue: Bool
    var visible: Bool

    init(
        id: Int,
        pIdx: Int,
        start: Int,
        end: Int,
        text: String,
        spokenText: String? = nil,
        isDialogue: Bool = false,
        visible: Bool = false
    ) {
        self.id = id
        self.pIdx = pIdx
        self.start = start
        self.end = end
        self.text = text
        let cleaned = (spokenText ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        self.spokenText = cleaned.isEmpty ? text : cleaned
        self.isDialogue = isDialogue
        self.visible = visible
    }
}

// MARK: - 听书精品内置声线、多角色剧本与跨语种默认方案模型

struct BookTTSSpeakerInfo: Codable, Hashable, Identifiable, Sendable {
    var id: String { name }
    var name: String = ""
    var gender: String = "neutral"
    var archetype: String = ""
    var trait: String = ""
    var voiceId: String = ""
    var lineCount: Int = 0

    init(name: String, gender: String = "neutral", archetype: String = "", trait: String = "", voiceId: String = "", lineCount: Int = 0) {
        self.name = name
        self.gender = gender
        self.archetype = archetype
        self.trait = trait
        self.voiceId = voiceId
        self.lineCount = lineCount
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? ""
        gender = (try? c.decodeIfPresent(String.self, forKey: .gender)) ?? "neutral"
        archetype = (try? c.decodeIfPresent(String.self, forKey: .archetype)) ?? ""
        trait = (try? c.decodeIfPresent(String.self, forKey: .trait)) ?? ""
        voiceId = (try? c.decodeIfPresent(String.self, forKey: .voiceId)) ?? ""
        lineCount = (try? c.decodeIfPresent(Int.self, forKey: .lineCount)) ?? 0
    }

    enum CodingKeys: String, CodingKey { case name, gender, archetype, trait, voiceId, lineCount }
}

struct BookTTSScriptEnvelope: Codable, Sendable {
    var ok: Bool = true
    var bookId: Int = 0
    var chapterIndex: Int = 0
    var engine: String = "fish-audio"
    var mode: String = "heuristic"
    var directorVersion: String = ""
    var cacheHit: Bool = false
    var partial: Bool = false
    var speakers: [BookTTSSpeakerInfo] = []
    var assignments: [String: String] = [:]
    var emotions: [String: String] = [:]
    var irodoriLines: [String: String] = [:]
    var styleCaptions: [String: String] = [:]
    var cast: [String: String] = [:]

    init(ok: Bool = true, bookId: Int = 0, chapterIndex: Int = 0, engine: String = "fish-audio", mode: String = "heuristic", directorVersion: String = "", cacheHit: Bool = false, partial: Bool = false, speakers: [BookTTSSpeakerInfo] = [], assignments: [String: String] = [:], emotions: [String: String] = [:], irodoriLines: [String: String] = [:], styleCaptions: [String: String] = [:], cast: [String: String] = [:]) {
        self.ok = ok
        self.bookId = bookId
        self.chapterIndex = chapterIndex
        self.engine = engine
        self.mode = mode
        self.directorVersion = directorVersion
        self.cacheHit = cacheHit
        self.partial = partial
        self.speakers = speakers
        self.assignments = assignments
        self.emotions = emotions
        self.irodoriLines = irodoriLines
        self.styleCaptions = styleCaptions
        self.cast = cast
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        bookId = (try? c.decodeIfPresent(Int.self, forKey: .bookId)) ?? 0
        chapterIndex = (try? c.decodeIfPresent(Int.self, forKey: .chapterIndex)) ?? 0
        engine = (try? c.decodeIfPresent(String.self, forKey: .engine)) ?? "fish-audio"
        mode = (try? c.decodeIfPresent(String.self, forKey: .mode)) ?? "heuristic"
        directorVersion = (try? c.decodeIfPresent(String.self, forKey: .directorVersion)) ?? ""
        cacheHit = (try? c.decodeIfPresent(Bool.self, forKey: .cacheHit)) ?? false
        partial = (try? c.decodeIfPresent(Bool.self, forKey: .partial)) ?? false
        speakers = (try? c.decodeIfPresent([BookTTSSpeakerInfo].self, forKey: .speakers)) ?? []
        assignments = (try? c.decodeIfPresent([String: String].self, forKey: .assignments)) ?? [:]
        emotions = (try? c.decodeIfPresent([String: String].self, forKey: .emotions)) ?? [:]
        irodoriLines = (try? c.decodeIfPresent([String: String].self, forKey: .irodoriLines)) ?? [:]
        styleCaptions = (try? c.decodeIfPresent([String: String].self, forKey: .styleCaptions)) ?? [:]
        cast = (try? c.decodeIfPresent([String: String].self, forKey: .cast)) ?? [:]
    }

    enum CodingKeys: String, CodingKey {
        case ok, bookId, chapterIndex, engine, mode, directorVersion, cacheHit, partial
        case speakers, assignments, emotions, irodoriLines, styleCaptions, cast
    }
}

struct BookTTSCastEnvelope: Codable, Sendable {
    var ok: Bool = true
    var bookId: Int = 0
    var engine: String = "fish-audio"
    var cast: [String: String] = [:]

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        bookId = (try? c.decodeIfPresent(Int.self, forKey: .bookId)) ?? 0
        engine = (try? c.decodeIfPresent(String.self, forKey: .engine)) ?? "fish-audio"
        cast = (try? c.decodeIfPresent([String: String].self, forKey: .cast)) ?? [:]
    }

    enum CodingKeys: String, CodingKey { case ok, bookId, engine, cast }
}

struct BookTTSServerSentence: Codable, Sendable {
    var id: Int = 0
    var pIdx: Int = 0
    var start: Int = 0
    var end: Int = 0
    var text: String = ""
    var spokenText: String = ""
    var isDialogue: Bool = false
    var visible: Bool = true

    init(id: Int = 0, pIdx: Int = 0, start: Int = 0, end: Int = 0, text: String = "", spokenText: String = "", isDialogue: Bool = false, visible: Bool = true) {
        self.id = id
        self.pIdx = pIdx
        self.start = start
        self.end = end
        self.text = text
        self.spokenText = spokenText.isEmpty ? text : spokenText
        self.isDialogue = isDialogue
        self.visible = visible
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decodeIfPresent(Int.self, forKey: .id)) ?? 0
        pIdx = (try? c.decodeIfPresent(Int.self, forKey: .pIdx)) ?? 0
        start = (try? c.decodeIfPresent(Int.self, forKey: .start)) ?? 0
        end = (try? c.decodeIfPresent(Int.self, forKey: .end)) ?? 0
        text = (try? c.decodeIfPresent(String.self, forKey: .text)) ?? ""
        let sp = (try? c.decodeIfPresent(String.self, forKey: .spokenText)) ?? ""
        spokenText = sp.isEmpty ? text : sp
        isDialogue = (try? c.decodeIfPresent(Bool.self, forKey: .isDialogue)) ?? false
        visible = (try? c.decodeIfPresent(Bool.self, forKey: .visible)) ?? true
    }

    enum CodingKeys: String, CodingKey { case id, pIdx, start, end, text, spokenText, isDialogue, visible }
}

struct BookTTSChapterEnvelope: Codable, Sendable {
    var ok: Bool = true
    var bookId: Int = 0
    var chapterIndex: Int = 0
    var chapterTitle: String = ""
    var language: String = "ja"
    var totalChapters: Int = 0
    var hasNext: Bool = false
    var sentences: [BookTTSServerSentence] = []

    init(
        ok: Bool = true,
        bookId: Int = 0,
        chapterIndex: Int = 0,
        chapterTitle: String = "",
        language: String = "ja",
        totalChapters: Int = 0,
        hasNext: Bool = false,
        sentences: [BookTTSServerSentence] = []
    ) {
        self.ok = ok
        self.bookId = bookId
        self.chapterIndex = chapterIndex
        self.chapterTitle = chapterTitle
        self.language = language
        self.totalChapters = totalChapters
        self.hasNext = hasNext
        self.sentences = sentences
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try? c.decodeIfPresent(Bool.self, forKey: .ok)) ?? true
        bookId = (try? c.decodeIfPresent(Int.self, forKey: .bookId)) ?? 0
        chapterIndex = (try? c.decodeIfPresent(Int.self, forKey: .chapterIndex)) ?? 0
        chapterTitle = (try? c.decodeIfPresent(String.self, forKey: .chapterTitle)) ?? ""
        language = (try? c.decodeIfPresent(String.self, forKey: .language)) ?? "ja"
        totalChapters = (try? c.decodeIfPresent(Int.self, forKey: .totalChapters)) ?? 0
        hasNext = (try? c.decodeIfPresent(Bool.self, forKey: .hasNext)) ?? false
        sentences = (try? c.decodeIfPresent([BookTTSServerSentence].self, forKey: .sentences)) ?? []
    }

    enum CodingKeys: String, CodingKey { case ok, bookId, chapterIndex, chapterTitle, language, totalChapters, hasNext, sentences }
}

struct BookTTSLangProfile: Codable, Hashable, Sendable {
    var model: String = ""
    var voice: String = ""
    var rate: Double = 1.0
    var dualVoice: Bool = true
    var multiVoice: Bool = true
    var dialogueVoice: String = ""
    var emotionTags: Bool = true

    init() {}
    init(model: String, voice: String, rate: Double, dualVoice: Bool, multiVoice: Bool, dialogueVoice: String, emotionTags: Bool = true) {
        self.model = model
        self.voice = voice
        self.rate = rate
        self.dualVoice = dualVoice
        self.multiVoice = multiVoice
        self.dialogueVoice = dialogueVoice
        self.emotionTags = emotionTags
    }
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        model = (try? c.decodeIfPresent(String.self, forKey: .model)) ?? ""
        voice = (try? c.decodeIfPresent(String.self, forKey: .voice)) ?? ""
        rate = (try? c.decodeIfPresent(Double.self, forKey: .rate)) ?? 1.0
        dualVoice = (try? c.decodeIfPresent(Bool.self, forKey: .dualVoice)) ?? true
        multiVoice = (try? c.decodeIfPresent(Bool.self, forKey: .multiVoice)) ?? true
        dialogueVoice = (try? c.decodeIfPresent(String.self, forKey: .dialogueVoice)) ?? ""
        emotionTags = (try? c.decodeIfPresent(Bool.self, forKey: .emotionTags)) ?? true
    }
    var isConfigured: Bool { !model.isEmpty || !voice.isEmpty }
    var jsonObject: [String: Any] {
        [
            "model": model, "voice": voice, "rate": rate,
            "dual_voice": dualVoice, "multi_voice": multiVoice,
            "dialogue_voice": dialogueVoice, "emotion_tags": emotionTags,
        ]
    }
    enum CodingKeys: String, CodingKey { case model, voice, rate, dualVoice, multiVoice, dialogueVoice, emotionTags }
}

struct BookTTSPronunciationRule: Codable, Hashable, Identifiable, Sendable {
    var id: String = ""
    var source: String = ""
    var reading: String = ""
    var scope: String = "book"
    var bookId: Int? = nil
    var lang: String = "auto"

    init(id: String = UUID().uuidString, source: String, reading: String, scope: String = "book", bookId: Int? = nil, lang: String = "auto") {
        self.id = id
        self.source = source
        self.reading = reading
        self.scope = scope
        self.bookId = bookId
        self.lang = lang
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? UUID().uuidString
        source = (try? c.decodeIfPresent(String.self, forKey: .source)) ?? ""
        reading = (try? c.decodeIfPresent(String.self, forKey: .reading)) ?? ""
        scope = (try? c.decodeIfPresent(String.self, forKey: .scope)) ?? "book"
        bookId = try? c.decodeIfPresent(Int.self, forKey: .bookId)
        lang = (try? c.decodeIfPresent(String.self, forKey: .lang)) ?? "auto"
    }

    enum CodingKeys: String, CodingKey { case id, source, reading, scope, bookId, lang }
}

struct BookTTSPronunciationsEnvelope: Codable, Sendable {
    var ok: Bool = true
    var rules: [BookTTSPronunciationRule] = []
    enum CodingKeys: String, CodingKey { case ok, rules }
}

struct BookTTSDefaults: Codable, Hashable, Sendable {
    var ja: BookTTSLangProfile = BookTTSLangProfile()
    var zh: BookTTSLangProfile = BookTTSLangProfile()
    var en: BookTTSLangProfile = BookTTSLangProfile()
    var castPool: [String] = []

    init() {}
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ja = (try? c.decodeIfPresent(BookTTSLangProfile.self, forKey: .ja)) ?? BookTTSLangProfile()
        zh = (try? c.decodeIfPresent(BookTTSLangProfile.self, forKey: .zh)) ?? BookTTSLangProfile()
        en = (try? c.decodeIfPresent(BookTTSLangProfile.self, forKey: .en)) ?? BookTTSLangProfile()
        castPool = (try? c.decodeIfPresent([String].self, forKey: .castPool)) ?? []
    }
    func profile(for lang: String) -> BookTTSLangProfile {
        switch lang.lowercased().prefix(2) {
        case "zh": return zh
        case "en": return en
        default: return ja
        }
    }
    enum CodingKeys: String, CodingKey { case ja, zh, en, castPool }
}

struct BookTTSDefaultsEnvelope: Codable, Sendable {
    var ok: Bool = true
    var defaults: BookTTSDefaults = BookTTSDefaults()
    enum CodingKeys: String, CodingKey { case ok, defaults }
}

extension BookTTSVoice {
    private static func fishPreset(
        _ id: String,
        _ name: String,
        _ lang: String,
        _ category: String,
        _ gender: String,
        _ archetype: String,
        _ description: String
    ) -> BookTTSVoice {
        BookTTSVoice(
            name: name,
            referenceId: id,
            lang: lang,
            description: description,
            sampleAudio: id.isEmpty ? "" : "/api/books/tts/preview?model=fish-audio&voice=\(id)",
            category: category,
            gender: gender,
            archetype: archetype,
            builtin: true
        )
    }

    static let curatedFishPresets: [BookTTSVoice] = [
        fishPreset("", "Fish 默认声线", "auto", "default", "neutral", "narrator", "不指定音色 ID，由模型自动匹配声线"),
        fishPreset("ccdb58867c584a329a38a7bf44243b73", "伊地知虹夏", "ja", "anime", "female", "female_lively", "孤独摇滚 · 元气温暖日语少女音"),
        fishPreset("6b6dff0862d1454f84f99147e3475f79", "後藤ひとり (波奇)", "ja", "anime", "female", "female_young", "孤独摇滚 · 轻柔怯生生的粉色吉他少女音"),
        fishPreset("93ce6c71c6194044b98d3cc72340d0bb", "喜多郁代", "ja", "anime", "female", "female_lively", "孤独摇滚 · 明亮清脆的阳光主唱少女音"),
        fishPreset("5a7a3dec0d9c415db57e9a7ce2ecee51", "芙莉莲 (フリーレン)", "ja", "anime", "female", "female_calm", "淡然沉静精灵感日语女声，长文极耐听"),
        fishPreset("5fcac466aff940f2a15608e5f711e7a8", "菲伦 (フェルン)", "ja", "anime", "female", "female_calm", "葬送的芙莉莲 · 端庄克制的礼貌女声"),
        fishPreset("fb8007507aee4f568cba0fc10c8faa7d", "早見沙織", "ja", "anime", "female", "female_gentle", "清透温润声优声线，文艺叙事与女主绝配"),
        fishPreset("9d6c4f3cc3c4447daf14b44d521f4fd9", "月見ヤチヨ (超辉夜姬)", "ja", "anime", "female", "female_lively", "超辉夜姬 · 早见沙织清亮灵动声线"),
        fishPreset("32ae408651164b5fa23edb5f585cd3da", "花澤香菜", "ja", "anime", "female", "female_gentle", "柔和甜润的经典声优女声，长听轻松"),
        fishPreset("1073daa4bcb44ca38d9e656fb7c7e0e3", "薇尔莉特 (Violet)", "ja", "anime", "female", "female_calm", "紫罗兰永恒花园 · 沉静克制的书信朗读感"),
        fishPreset("37aeb9c533b5420ca5d3261633c7fb10", "香風智乃 (チノ)", "ja", "anime", "female", "female_young", "点兔 · 轻柔安静的小女孩声线"),
        fishPreset("c4974128a82e4a488c213014754ecd11", "井ノ上たきな", "ja", "anime", "female", "female_cool", "莉可丽丝 · 清冷利落的少女声线"),
        fishPreset("1166f92a08984751be3141c02fa694a8", "天童アリス", "ja", "anime", "female", "female_lively", "蔚蓝档案 · 清亮可爱元气少女音"),
        fishPreset("b9b76d45a2934d03a054234cd0128ae4", "聖園ミカ", "ja", "anime", "female", "female_gentle", "蔚蓝档案 · 轻软带气声的甜美少女音"),
        fishPreset("43882917c81846d7a7c180af0ca617d4", "アロナ", "ja", "anime", "female", "female_young", "蔚蓝档案 · 俏皮活泼的助手少女音"),
        fishPreset("0ca0eccd5186452b8fcae005d2fad8a6", "杜野凛世", "ja", "anime", "female", "female_calm", "闪耀色彩 · 古典雅致的大和抚子声线"),
        fishPreset("5379e4a6a06e4ddebfb534b7008624cf", "樋口円香", "ja", "anime", "female", "female_cool", "闪耀色彩 · 冷静自然、不甜腻的少女音"),
        fishPreset("44e631ff693443a0b7fc97c3b7a9fffa", "宵崎奏", "ja", "anime", "female", "female_calm", "25時 · 轻缓安静的深夜透明声线"),
        fishPreset("202a2e1f7aaa4422ac7ea259bc195816", "暁山瑞希", "ja", "anime", "female", "female_lively", "25時 · 明快灵动、情绪鲜活的少女音"),
        fishPreset("4bd087e7d27043fb8757575594779dfa", "長﨑そよ (日配)", "ja", "anime", "female", "female_gentle", "MyGO · 柔和优雅的温婉大小姐声线"),
        fishPreset("c980231d66b34d178ddd4e526f0c3549", "豊川祥子 (日配)", "ja", "anime", "female", "female_cool", "Ave Mujica · 凛然果决的大小姐声线"),
        fishPreset("63968837b9ea45c2a3dd0d44af51c09b", "井芹仁菜 (日配)", "ja", "anime", "female", "female_lively", "GBC · 率真鲜活、有情绪张力的少女音"),
        fishPreset("c2598fac864e4412acd58f8e64cf2620", "椎名真昼", "ja", "anime", "female", "female_gentle", "邻家天使 · 澄澈温柔的日常女声"),
        fishPreset("dbb7d501cb154cf19287437e05326de4", "平沢唯", "ja", "anime", "female", "female_lively", "轻音少女 · 松弛可爱的元气日常少女音"),
        fishPreset("dc553a4c656843bf849b03be6f9b52e2", "中野梓", "ja", "anime", "female", "female_young", "轻音少女 · 清脆认真的学妹少女音"),
        fishPreset("d1a1a920956c40c0bac4ef6a92c92a20", "东海帝王 (Tokai Teio)", "ja", "anime", "female", "female_lively", "赛马娘 · 清亮活泼元气少女音"),
        fishPreset("0c7771ca5910484e8a4933068017fcee", "蕾姆 (レム)", "ja", "anime", "female", "female_gentle", "Re:0 · 温柔轻柔日语少女音"),
        fishPreset("3ae335faf7b4498993d63ad9185ea6db", "星街すいせい", "ja", "anime", "female", "female_cool", "清亮明快带英气的偶像女声"),
        fishPreset("0089dce5fefb4c6ba9b9f2f0debe1ddc", "落ち着いた女性", "ja", "narration", "female", "narrator", "温润沉静的日语文学朗读女声，长听极稳"),
        fishPreset("5da7f24e9e274f91b2b677669c818ce9", "しおり Shiori", "ja", "narration", "female", "female_gentle", "柔和放松的日常治愈朗读女声"),
        fishPreset("de56b131b471497ba561293cead2ddea", "おっとり女性", "ja", "narration", "female", "female_gentle", "温软亲切、节奏舒缓的日语女声"),
        fishPreset("bf3da65f433a45759b4e07d56fee41fd", "つむぎ", "ja", "narration", "female", "female_young", "自然通透的 17 岁 JK 感女声，不夹不腻"),
        fishPreset("297a6fd278df47c3b9da9bfdf55ac89a", "さとる Satoru", "ja", "narration", "male", "male_young", "清爽沉静的日语青年男声，适合旁白或男主"),
        fishPreset("45c5d3723c9c42f598e4776dcfd5f02d", "落ち着いた男性", "ja", "supporting", "male", "male_calm", "知性稳重的成年日语男声"),
        fishPreset("d738c70d206149e69f8e3b6fc8af9d96", "じん Jin", "ja", "supporting", "male", "male_mature", "温厚亲切的中年男声，适合店长/前辈/大叔"),
        fishPreset("c3f03b898d1948ff96872bc324687b93", "朗読おじさん", "ja", "supporting", "male", "male_mature", "沉静老练的故事大叔声线"),
        fishPreset("6b3310e2778747ccbd831bd511ad9824", "津田健次郎", "ja", "supporting", "male", "male_deep", "低沉富有磁性的成熟日语男声"),
        fishPreset("2ba82b7fce4e46aebabba64225a5c7e6", "中村悠一", "ja", "supporting", "male", "male_calm", "从容稳健的经典男主声优声线"),
        fishPreset("827be896a6954a8199ce4b2baad6af36", "五条悟", "ja", "supporting", "male", "male_young", "慵懒磁性的二次元日语男声"),
        fishPreset("ed3a1c523b524870a85a5a76cb1e0c3d", "10代元気少年", "ja", "supporting", "male", "male_teen", "清爽活泼的日语少年角色声线"),
        fishPreset("181b18271bb744088eadc12be37ab637", "达妮娅 · 娅娅", "zh", "anime", "female", "female_gentle", "鸣潮 · 甜润温柔带神秘感的少女音"),
        fishPreset("80a90b9484c84d388151045c8feac19e", "西格莉卡 · 粑粑柑", "zh", "anime", "female", "female_lively", "鸣潮 · 灿烂元气活泼少女音"),
        fishPreset("e488ebeadd83496b97a3cd472dcd04ab", "天童爱丽丝 (中配)", "zh", "anime", "female", "female_young", "蔚蓝档案 · 清脆可爱的中文少女音"),
        fishPreset("f4aef0e2531b44bb84b22eff166b90b8", "小鸟游星野", "zh", "anime", "female", "female_calm", "蔚蓝档案 · 轻软慵懒的治愈中文少女音"),
        fishPreset("c5c17c9709384ba9a4b294662a2af0b1", "千早爱音", "zh", "anime", "female", "female_lively", "MyGO · 灵动自然的中文二次元少女音"),
        fishPreset("b4f70fdef5f943c2bf43db00e80ad680", "高松灯", "zh", "anime", "female", "female_young", "MyGO · 纤细真挚的中文二次元少女音"),
        fishPreset("adf4c48fa2e944ec8c8c743b4aa2e003", "长崎素世", "zh", "anime", "female", "female_gentle", "MyGO · 温婉柔和的中文女声"),
        fishPreset("8ce20e146c9545619e5f6f4c95564a2d", "丰川祥子", "zh", "anime", "female", "female_cool", "Ave Mujica · 清晰明快的大小姐中文女声"),
        fishPreset("4ca68a299cb24ae599dbb828dc31a73c", "井芹仁菜", "zh", "anime", "female", "female_lively", "GBC · 情绪鲜明的中文二次元少女音"),
        fishPreset("79b9954c15f24deeab2319ec5f44f3b0", "流萤", "zh", "anime", "female", "female_gentle", "崩铁 · 温柔清甜的中文少女音，长听柔和"),
        fishPreset("1929ea04f2c141e0bd5625610f95a150", "芙宁娜", "zh", "anime", "female", "female_lively", "原神 · 俏皮灵动带舞台感的中文女声"),
        fishPreset("5a9fc65e513245698fe1f9f77617b849", "八重神子", "zh", "anime", "female", "female_mature", "原神 · 优雅从容的中文御姐声线"),
        fishPreset("faccba1a8ac54016bcfc02761285e67f", "温柔动听女声", "zh", "narration", "female", "narrator", "抑扬顿挫、温柔耐听的中文小说叙事女声"),
        fishPreset("7708bff4633b4f55a636fa8075160eca", "灵动少女幻音", "zh", "narration", "female", "female_young", "清亮感性的中文轻小说叙事女声"),
        fishPreset("4d0e64e39e4b4f31a816f133795c0db5", "冯老师 · 温暖磁性", "zh", "narration", "male", "narrator", "沉静温厚的中文男声旁白，读社科与文学极稳"),
        fishPreset("6fc59d2b56cf402eb572934114c8d8aa", "平稳叙事男声", "zh", "supporting", "male", "male_mature", "情绪平稳的成熟中文故事男声"),
        fishPreset("e3eadb0f35df4c4b98cf0e4e1c6b302a", "沉稳青年男声", "zh", "supporting", "male", "male_young", "年轻沉稳、清晰自然的中文男声"),
        fishPreset("933563129e564b19a115bedd57b7406a", "Sarah", "en", "narration", "female", "narrator", "自然生动的英文朗读女声"),
    ]
}

struct BookTTSPrepareStatus: Codable, Sendable {
    var running: Bool = false
    var status: String = "idle"
    var chaptersTotal: Int = 0
    var chaptersDirected: Int = 0
    var directedChapterIndices: [Int] = []
    var weakChapters: [Int] = []
    var voicesStatus: String = "pending"
    var voicesDetail: String = ""
    var voicesBoundCount: Int = 0
    var scriptStatus: String = "pending"
    var scriptDetail: String = ""
    var error: String = ""
    var irodoriOnline: Bool = false
    var irodoriSteps: Int = 0

    var isFullReady: Bool {
        chaptersTotal > 0 && chaptersDirected >= chaptersTotal && weakChapters.isEmpty
    }

    init(
        running: Bool = false,
        status: String = "idle",
        chaptersTotal: Int = 0,
        chaptersDirected: Int = 0,
        directedChapterIndices: [Int] = [],
        weakChapters: [Int] = [],
        voicesStatus: String = "pending",
        voicesDetail: String = "",
        voicesBoundCount: Int = 0,
        scriptStatus: String = "pending",
        scriptDetail: String = "",
        error: String = "",
        irodoriOnline: Bool = false,
        irodoriSteps: Int = 0
    ) {
        self.running = running
        self.status = status
        self.chaptersTotal = chaptersTotal
        self.chaptersDirected = chaptersDirected
        self.directedChapterIndices = directedChapterIndices
        self.weakChapters = weakChapters
        self.voicesStatus = voicesStatus
        self.voicesDetail = voicesDetail
        self.voicesBoundCount = voicesBoundCount
        self.scriptStatus = scriptStatus
        self.scriptDetail = scriptDetail
        self.error = error
        self.irodoriOnline = irodoriOnline
        self.irodoriSteps = irodoriSteps
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        running = (try? c.decodeIfPresent(Bool.self, forKey: .running)) ?? false
        status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "idle"
        chaptersTotal = (try? c.decodeIfPresent(Int.self, forKey: .chaptersTotal)) ?? 0
        chaptersDirected = (try? c.decodeIfPresent(Int.self, forKey: .chaptersDirected)) ?? 0
        directedChapterIndices = (try? c.decodeIfPresent([Int].self, forKey: .directedChapterIndices)) ?? []
        weakChapters = (try? c.decodeIfPresent([Int].self, forKey: .weakChapters)) ?? []
        voicesStatus = (try? c.decodeIfPresent(String.self, forKey: .voicesStatus)) ?? "pending"
        voicesDetail = (try? c.decodeIfPresent(String.self, forKey: .voicesDetail)) ?? ""
        voicesBoundCount = (try? c.decodeIfPresent(Int.self, forKey: .voicesBoundCount)) ?? 0
        scriptStatus = (try? c.decodeIfPresent(String.self, forKey: .scriptStatus)) ?? "pending"
        scriptDetail = (try? c.decodeIfPresent(String.self, forKey: .scriptDetail)) ?? ""
        error = (try? c.decodeIfPresent(String.self, forKey: .error)) ?? ""
        irodoriOnline = (try? c.decodeIfPresent(Bool.self, forKey: .irodoriOnline)) ?? false
        irodoriSteps = (try? c.decodeIfPresent(Int.self, forKey: .irodoriSteps)) ?? 0
    }
}
