"""手表后台录音保活不得占用锻炼圆环。

用户 2026-11-19 原话：「现在有一个问题，它会直接占用我的锻炼时间。我明明没有锻炼，没有运动，它变成了在锻炼运动。」
保活只允许：`UIBackgroundModes: audio` + 常驻 `AVAudioEngine` 切段，或 Apple 写明不计入锻炼时间的后台会话。
当前手表工程走的是前一条。本文件不改业务代码，只把这一点钉住：

- 手表录音路径的可执行代码不得创建 `HKWorkoutSession`，不得调用开始锻炼；
- 注释里点名这些 API（用来写明「不用」）不算创建；
- 音频后台模式、引擎、无缝切段、传完才删的上传必须还在。

只读仓库文件，不连库、不连网。
"""

from __future__ import annotations

import plistlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IOS = ROOT / "clients" / "ios"
WATCH_RECORDER = IOS / "Watch" / "WatchRecorder.swift"
SEGMENT_WRITER = IOS / "Shared" / "SeamlessAudioSegmentWriter.swift"
WATCH_INTENTS = IOS / "Watch" / "WatchActionIntents.swift"
WATCH_TRANSFER = IOS / "Shared" / "WatchTransfer.swift"
WATCH_PLIST = IOS / "Watch" / "Info.plist"
WATCH_ENTITLEMENTS = IOS / "Watch" / "HibiWatch.entitlements"
PROJECT_YML = IOS / "project.yml"

# 出现在可执行代码里就会开一段计入绿色锻炼环的会话，或调用开始锻炼。
FORBIDDEN_TOKENS = (
    "HKWorkoutSession",
    "HKLiveWorkoutBuilder",
    "HKWorkoutBuilder",
    "HKWorkoutRouteBuilder",
    "HKWorkoutConfiguration",
    "StartWorkoutIntent",
    "startWatchApp",
    "beginCollection",
    "startWorkout",
    "endWorkout",
    "workout-processing",
)
START_ACTIVITY = re.compile(r"startActivity\s*\(\s*with\s*:")


class _Scanner:
    """按 Swift 词法抹掉注释和字符串，输出与原文等长，行号对齐。插值里的代码保留。"""

    def __init__(self, src: str) -> None:
        self.src = src
        self.n = len(src)
        self.i = 0
        self.out: list[str] = []

    def peek(self, text: str) -> bool:
        return self.src.startswith(text, self.i)

    def blank(self, count: int) -> None:
        for _ in range(count):
            if self.i >= self.n:
                return
            ch = self.src[self.i]
            self.out.append("\n" if ch == "\n" else " ")
            self.i += 1

    def emit(self) -> None:
        self.out.append(self.src[self.i])
        self.i += 1

    def scan_code(self, in_interpolation: bool = False) -> None:
        paren = 1 if in_interpolation else 0
        while self.i < self.n:
            if self.peek("//"):
                while self.i < self.n and self.src[self.i] != "\n":
                    self.blank(1)
                continue
            if self.peek("/*"):
                self._block_comment()
                continue
            if self._try_raw_string():
                continue
            if self.peek('"""') or self.src[self.i] == '"':
                self._string()
                continue
            if in_interpolation and self.src[self.i] == "(":
                paren += 1
            elif in_interpolation and self.src[self.i] == ")":
                paren -= 1
                self.emit()
                if paren == 0:
                    return
                continue
            self.emit()

    def _block_comment(self) -> None:
        self.blank(2)
        depth = 1
        while self.i < self.n and depth:
            if self.peek("/*"):
                depth += 1
                self.blank(2)
                continue
            if self.peek("*/"):
                depth -= 1
                self.blank(2)
                continue
            self.blank(1)

    def _string(self) -> None:
        qlen = 3 if self.peek('"""') else 1
        self.blank(qlen)
        quote = '"' * qlen
        while self.i < self.n and not self.peek(quote):
            if qlen == 1 and self.peek("\\("):
                self.blank(2)
                self.scan_code(in_interpolation=True)
                continue
            if qlen == 1 and self.src[self.i] == "\\" and self.i + 1 < self.n:
                self.blank(2)
                continue
            self.blank(1)
        if self.peek(quote):
            self.blank(qlen)

    def _try_raw_string(self) -> bool:
        hashes = 0
        while self.i + hashes < self.n and self.src[self.i + hashes] == "#":
            hashes += 1
        if hashes == 0 or self.i + hashes >= self.n or self.src[self.i + hashes] != '"':
            return False
        qlen = 3 if self.src.startswith('"""', self.i + hashes) else 1
        self.blank(hashes + qlen)
        closer = ('"' * qlen) + ("#" * hashes)
        while self.i < self.n and not self.peek(closer):
            self.blank(1)
        if self.peek(closer):
            self.blank(len(closer))
        return True

    def run(self) -> str:
        self.scan_code()
        text = "".join(self.out)
        if len(text) != self.n:
            raise RuntimeError(f"词法掩码长度不对：{len(text)} != {self.n}")
        return text


def mask_non_executable(src: str) -> str:
    return _Scanner(src).run()


def _line(src: str, index: int) -> int:
    return src.count("\n", 0, index) + 1


def forbidden_hits(src: str) -> list[str]:
    """返回可执行代码里的锻炼会话调用，格式 `行号:标识`。注释和字符串不算。"""
    masked = mask_non_executable(src)
    hits: list[str] = []
    for token in FORBIDDEN_TOKENS:
        pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(token)}(?![A-Za-z0-9_])")
        for match in pattern.finditer(masked):
            hits.append(f"{_line(src, match.start())}:{token}")
    for match in START_ACTIVITY.finditer(masked):
        hits.append(f"{_line(src, match.start())}:startActivity(with:)")
    return hits


def extract_brace_body(src: str, signature: str) -> str:
    """取第一个 `signature` 后面那对花括号里的原文。字符串和注释里的括号不计。"""
    masked = mask_non_executable(src)
    start = src.find(signature)
    if start < 0:
        raise AssertionError(f"找不到 `{signature}`")
    brace = masked.find("{", start)
    if brace < 0:
        raise AssertionError(f"`{signature}` 后面没有左花括号")
    depth = 0
    for index in range(brace, len(masked)):
        if masked[index] == "{":
            depth += 1
        elif masked[index] == "}":
            depth -= 1
            if depth == 0:
                return src[brace + 1:index]
    raise AssertionError(f"`{signature}` 的花括号没有闭合")


def target_block(yml: str, name: str) -> str:
    lines = yml.splitlines(keepends=True)
    start = None
    for index, line in enumerate(lines):
        if line.startswith(f"  {name}:"):
            start = index
            break
    if start is None:
        raise AssertionError(f"project.yml 里没有 target `{name}`")
    end = len(lines)
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent <= 2:
            end = index
            break
    return "".join(lines[start:end])


def background_modes(block: str) -> list[str]:
    modes: list[str] = []
    capturing = False
    cap_indent = 0
    inline = re.compile(r"UIBackgroundModes:\s*\[(.*)\]\s*$")
    for line in block.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        found = inline.fullmatch(stripped)
        if found:
            return [part.strip() for part in found.group(1).split(",") if part.strip()]
        if stripped == "UIBackgroundModes:":
            capturing = True
            cap_indent = indent
            modes = []
            continue
        if capturing:
            if indent <= cap_indent:
                capturing = False
            elif stripped.startswith("- "):
                modes.append(stripped[2:].strip())
    return modes


def keepalive_swift_files() -> list[Path]:
    files = sorted((IOS / "Watch").rglob("*.swift"))
    files += sorted((IOS / "WatchWidget").rglob("*.swift"))
    files += [SEGMENT_WRITER, WATCH_TRANSFER, IOS / "Shared" / "WatchComplicationState.swift"]
    missing = [str(path.relative_to(ROOT)) for path in files if not path.is_file()]
    assert not missing, f"保活路径上的文件不见了：{missing}"
    return files


def test_comment_and_string_do_not_count_as_starting_a_workout():
    """检测器必须能失败：真调用算，注释和字符串不算。否则这条测试钉不住。"""
    comment_only = "\n".join([
        "/// 零 `HKWorkoutSession`，脱离 `StartWorkoutIntent`，不 startWorkout()",
        "/* HKWorkoutSession(healthStore: store, configuration: config) */",
        "let engine = AVAudioEngine()",
        'let note = "不要 HKWorkoutSession"',
        'let raw = #"HKWorkoutSession"#"',
        "",
    ])
    assert forbidden_hits(comment_only) == []

    created = "\n".join([
        "let session = HKWorkoutSession(healthStore: store, configuration: HKWorkoutConfiguration())",
        "session.startActivity(with: Date())",
        "builder.beginCollection(withStart: Date())",
        "let intent = StartWorkoutIntent()",
        "store.startWatchApp(with: config)",
        "",
    ])
    hits = forbidden_hits(created)
    assert any(item.endswith(":HKWorkoutSession") for item in hits), hits
    assert any(item.endswith(":HKWorkoutConfiguration") for item in hits), hits
    assert any(item.endswith(":startActivity(with:)") for item in hits), hits
    assert any(item.endswith(":beginCollection") for item in hits), hits
    assert any(item.endswith(":StartWorkoutIntent") for item in hits), hits
    assert any(item.endswith(":startWatchApp") for item in hits), hits

    interpolated = 'let label = "session \\(HKWorkoutSession(healthStore: store, configuration: config))"\n'
    assert any(item.endswith(":HKWorkoutSession") for item in forbidden_hits(interpolated))


def test_brace_extractor_ignores_braces_inside_strings():
    src = "\n".join([
        'func start() async {',
        '    let label = "brace { still string"',
        "    try activateAudioSession()",
        "    try startEngineAndTap()",
        "}",
        "func stop() { deactivated() }",
        "",
    ])
    body = extract_brace_body(src, "func start() async")
    assert "activateAudioSession()" in body
    assert "startEngineAndTap()" in body
    assert "func stop" not in body
    assert "deactivated()" not in body


def test_watch_background_recording_does_not_start_a_workout():
    """后台录音保活路径不得创建 HKWorkoutSession，不得调用开始锻炼。"""
    offenders: list[str] = []
    for path in keepalive_swift_files():
        text = path.read_text(encoding="utf-8")
        for hit in forbidden_hits(text):
            offenders.append(f"{path.relative_to(ROOT)}:{hit}")
    assert offenders == [], "手表录音保活路径出现了锻炼会话调用：\n" + "\n".join(offenders)

    recorder = WATCH_RECORDER.read_text(encoding="utf-8")
    # 文件头注释会点名 HKWorkoutSession。掩码后必须消失，真调用则留在掩码里。
    masked = mask_non_executable(recorder)
    assert "HKWorkoutSession" not in masked
    assert "StartWorkoutIntent" not in masked
    assert "AVAudioEngine()" in masked

    intents = WATCH_INTENTS.read_text(encoding="utf-8")
    assert "struct HakoniwaWatchCaptureIntent: AppIntent" in intents
    assert "static let openAppWhenRun: Bool = true" in intents
    assert forbidden_hits(intents) == []

    for path in (WATCH_PLIST, WATCH_ENTITLEMENTS, IOS / "WatchWidget" / "Info.plist"):
        raw = path.read_text(encoding="utf-8")
        for token in (*FORBIDDEN_TOKENS, "HKWorkoutSession"):
            assert token not in raw, f"{path.relative_to(ROOT)} 含有 {token}"

    info = plistlib.loads(WATCH_PLIST.read_bytes())
    assert info.get("UIBackgroundModes") == ["audio"], info.get("UIBackgroundModes")

    yml = PROJECT_YML.read_text(encoding="utf-8")
    watch = target_block(yml, "HibiWatch")
    assert background_modes(watch) == ["audio"], background_modes(watch)
    for token in (*FORBIDDEN_TOKENS, "com.apple.developer.healthkit"):
        assert token not in watch, f"HibiWatch target 含有 {token}"

    entitlements = plistlib.loads(WATCH_ENTITLEMENTS.read_bytes())
    health_keys = [key for key in entitlements if "health" in key.lower() or "workout" in key.lower()]
    assert health_keys == [], health_keys


def test_watch_recording_still_rotates_segments_and_uploads_them():
    """切段和上传还在：引擎不中断地轮转，传完才删。"""
    recorder = WATCH_RECORDER.read_text(encoding="utf-8")
    writer = SEGMENT_WRITER.read_text(encoding="utf-8")
    transfer = WATCH_TRANSFER.read_text(encoding="utf-8")

    start = extract_brace_body(recorder, "func start() async")
    assert "activateAudioSession()" in start
    assert "startNewSession()" in start
    assert "startEngineAndTap()" in start
    assert forbidden_hits(start) == []

    session = extract_brace_body(recorder, "private func activateAudioSession() throws")
    assert "setCategory(.playAndRecord" in session
    assert "setActive(true)" in session
    assert "setActive(false" not in session

    engine = extract_brace_body(recorder, "private func startEngineAndTap() throws")
    assert "AVAudioEngine()" in engine
    assert "installTap(onBus: 0" in engine
    assert "eng.start()" in engine
    assert "setActive(false" not in engine
    assert forbidden_hits(engine) == []

    rotate = extract_brace_body(writer, "func rotate(")
    assert "closeCurrentLocked(now: now)" in rotate
    assert "openNextLocked(now: now)" in rotate
    assert "AVAudioEngine" not in mask_non_executable(rotate)
    assert "setActive(false" not in rotate

    append = extract_brace_body(writer, "func append(")
    assert "maxSegmentSeconds" in append
    assert "openNextLocked(now: now)" in append
    assert "closeCurrentLocked(now: now)" in append

    enqueue = extract_brace_body(recorder, "func enqueuePendingSegments()")
    assert "link.transfer(file:" in enqueue

    upload = extract_brace_body(recorder, "func transfer(file: URL, metadata: [String: Any])")
    assert "WCSession.default.transferFile(file, metadata: metadata)" in upload

    finished = extract_brace_body(recorder, "private func didFinishTransfer(url: URL, error: Error?)")
    nil_at = finished.find("error == nil")
    remove_at = finished.find("WatchSegmentRecovery.removeCompletedSegment(audioURL: url)")
    assert nil_at >= 0 and remove_at > nil_at, "上传成功之后才允许删掉已完成片段"

    assert "static let segmentSeconds: TimeInterval = 600" in transfer
    assert "maxSegmentSeconds: WatchTransfer.segmentSeconds" in recorder
