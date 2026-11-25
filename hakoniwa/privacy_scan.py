"""开源边界扫描器：数一批文件里每一类个人内容各有几处，不输出命中的原文。

两种规则：
- 通用规则写在这里：家目录路径、非保留域名的邮箱、公网 IP、转述用户的话的句式、年轮事实号的形状。
  这些只认形状，不含任何具体的人名、域名、账号。
- 个人词只从仓库外的私有词表读（默认 ~/.config/hakoniwa/privacy-words.txt，环境变量 HAKONIWA_PRIVACY_WORDS 可改）。
  每行「类别<Tab>词」，# 开头是注释。词表不存在时这部分跳过，并在输出里明说。
  这个文件和守门测试里不许写任何个人词：写进来就等于把词表公开了。

导出清单（open-source/export-manifest.txt）一行一个路径规则，写法同 git 的 pathspec：
不带通配符的是文件或目录前缀，带 * ? [ 的按 glob 匹配（* 也跨目录），以 ! 开头的是排除。

用法：
  python -m hakoniwa.privacy_scan [路径 ...]                 # 扫给定的路径（默认整个仓库跟踪的文件）
  python -m hakoniwa.privacy_scan --manifest                # 扫导出清单里的文件
  python -m hakoniwa.privacy_scan --manifest --check        # 和基线比，多了或少了都退出码 1
  python -m hakoniwa.privacy_scan --manifest --shrink-baseline   # 把基线里已经清掉的数改小（只减不增）
  加 --json 输出机器可读的结果；加 --files 列出每个文件每一类几处。
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import ipaddress
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "open-source/export-manifest.txt"
BASELINE = "open-source/scan-baseline.json"
DEFAULT_WORDS = "~/.config/hakoniwa/privacy-words.txt"
WORDS_ENV = "HAKONIWA_PRIVACY_WORDS"

# 不扫的文件：锁文件（依赖包的地址和哈希，没有个人内容，体积大）
SKIP_NAMES = {"uv.lock", "package-lock.json"}
MAX_BYTES = 4 * 1024 * 1024

# ---------- 通用规则 ----------

HOME_PATH = re.compile(r"/Users/[A-Za-z]|/home/[a-z]")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})")
IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.])")
USER_QUOTE = re.compile(r"用户(?:原话|：「|说)")
# 四五位的编号单独就算；更短的要跟在「年轮、事实、产物、待办」后面才算（#12 多半是别的编号）
FACT_ID = re.compile(r"(?<![&\w])#\d{4,5}(?![\w])|(?:年轮|事实|产物|待办)[^#\n]{0,4}#\d{1,3}(?![\w])")

# 保留给文档和测试的域名（RFC 2606 / 6761，以及各国注册局保留的 example 标签）
_RESERVED_TLDS = {"test", "example", "invalid", "localhost", "local"}
# 公共平台固定系统地址（并非个人邮箱）
_PUBLIC_SYSTEM_EMAILS = {"notifications@github.com"}
# 像邮箱、其实是文件名或包版本的（icon@2x.png、pkg@1.2.3）
_FILE_SUFFIXES = {"png", "jpg", "jpeg", "webp", "gif", "svg", "avif", "js", "mjs", "css", "json", "py", "ts", "map", "woff", "woff2"}


def _email_is_real(domain: str, full: str = "") -> bool:
    if full.lower() in _PUBLIC_SYSTEM_EMAILS:
        return False
    labels = domain.lower().split(".")
    if labels[-1] in _FILE_SUFFIXES or labels[-1] in _RESERVED_TLDS:
        return False
    if "example" in labels:
        return False
    return not all(lbl.isdigit() for lbl in labels[:-1])


def _ip_is_public(text: str) -> bool:
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False   # 版本号之类，某一段超过 255
    return ip.is_global


def _count_generic(text: str) -> dict[str, int]:
    out = {
        "home_path": len(HOME_PATH.findall(text)),
        "email": sum(1 for m in EMAIL.finditer(text) if _email_is_real(m.group(1), m.group(0))) if "@" in text else 0,
        "public_ip": sum(1 for m in IPV4.finditer(text) if _ip_is_public(m.group(1))),
        "user_quote": len(USER_QUOTE.findall(text)),
        "fact_id": len(FACT_ID.findall(text)) if "#" in text else 0,
    }
    return {k: v for k, v in out.items() if v}


GENERIC_CATEGORIES = ("home_path", "email", "public_ip", "user_quote", "fact_id")

# ---------- 私有词表 ----------


def words_path() -> Path:
    return Path(os.path.expanduser(os.environ.get(WORDS_ENV) or DEFAULT_WORDS))


class Words:
    """私有词表：按类别编成一个个正则。原文只在内存里，不打印、不写日志。"""

    def __init__(self, path: Path):
        self.path = path
        raw = path.read_bytes()
        self.sha256 = hashlib.sha256(raw).hexdigest()
        by_cat: dict[str, set[str]] = defaultdict(set)
        for line in raw.decode("utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "\t" not in line:
                continue
            cat, word = (s.strip() for s in line.split("\t", 1))
            if cat and word:
                by_cat[cat].add(word)
        self.categories = tuple(sorted(by_cat))
        self.count_words = sum(len(v) for v in by_cat.values())
        # 每个词一个正则，先用小写子串粗筛（快），文里有这个词才跑正则
        self._rx = {cat: [(w.lower(), self._compile(w)) for w in ws] for cat, ws in by_cat.items()}

    @staticmethod
    def _compile(w: str) -> re.Pattern[str]:
        e = re.escape(w)
        # 纯 ASCII 的词按整词配（cat 不配 concat），中日文直接配
        return re.compile(rf"(?<![A-Za-z0-9_]){e}(?![A-Za-z0-9_])" if w.isascii() else e, re.IGNORECASE)

    def count(self, text: str) -> dict[str, int]:
        low = text.lower()
        out = {}
        for cat, items in self._rx.items():
            n = sum(len(rx.findall(text)) for lw, rx in items if lw in low)
            if n:
                out[cat] = n
        return out


def load_words(path: Path | None = None) -> Words | None:
    p = path or words_path()
    return Words(p) if p.is_file() else None

# ---------- 文件清单 ----------


def tracked_files(root: Path = ROOT) -> list[str]:
    """仓库跟踪的文件；不是 git 仓库时（服务器上 rsync 过去的目录）退回到遍历目录。"""
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True)
        files = [f for f in out.stdout.decode("utf-8").split("\0") if f]
        if files:
            return [f for f in files if (root / f).is_file()]
    except (OSError, subprocess.CalledProcessError):
        pass
    skip_dirs = {".git", "__pycache__", "node_modules", ".venv", ".pytest_cache"}
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        for name in filenames:
            found.append(Path(dirpath, name).relative_to(root).as_posix())
    return sorted(found)


def read_manifest(root: Path = ROOT, manifest: str = MANIFEST) -> tuple[list[str], list[str]]:
    include, exclude = [], []
    for line in (root / manifest).read_text(encoding="utf-8").splitlines():
        line = line.split(" #", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        (exclude if line.startswith("!") else include).append(line.lstrip("!").rstrip("/"))
    return include, exclude


def _match(path: str, rule: str) -> bool:
    if any(c in rule for c in "*?["):
        return fnmatch.fnmatchcase(path, rule)
    return path == rule or path.startswith(rule + "/")


def manifest_files(root: Path = ROOT, manifest: str = MANIFEST, files: list[str] | None = None) -> list[str]:
    include, exclude = read_manifest(root, manifest)
    pool = files if files is not None else tracked_files(root)
    return sorted(f for f in pool if any(_match(f, r) for r in include) and not any(_match(f, r) for r in exclude))

# ---------- 扫描 ----------


def _read_text(fp: Path) -> str | None:
    try:
        if fp.name in SKIP_NAMES or fp.stat().st_size > MAX_BYTES:
            return None
        raw = fp.read_bytes()
    except OSError:
        return None
    if b"\0" in raw[:8192]:
        return None   # 二进制（图片、字体、视频）另走素材登记，见计划阶段 5
    return raw.decode("utf-8", errors="replace")


def scan(paths: list[str], root: Path = ROOT, words: Words | None = None) -> dict[str, dict[str, dict[str, int]]]:
    """返回 {"generic": {文件: {类别: 数}}, "personal": {...}}，只含有命中的文件。"""
    generic: dict[str, dict[str, int]] = {}
    personal: dict[str, dict[str, int]] = {}
    for rel in paths:
        text = _read_text(root / rel)
        if text is None:
            continue
        if g := _count_generic(text):
            generic[rel] = g
        if words and (p := words.count(text)):
            personal[rel] = p
    return {"generic": generic, "personal": personal}


def totals(hits: dict[str, dict[str, int]]) -> dict[str, tuple[int, int]]:
    """每一类：几个文件、几处。"""
    out: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for counts in hits.values():
        for cat, n in counts.items():
            out[cat][0] += 1
            out[cat][1] += n
    return {k: (v[0], v[1]) for k, v in sorted(out.items())}

# ---------- 基线（只减不增） ----------

# 只计数、不设卡的类别：角色名和作品名。计划第 5 节定了内部的人格标识符 v1 先当代号保留，
# 阶段 5 做人格包时再给提示词和界面文案加守门；现在卡它会挡住每天还在做的人格相关功能。
UNGUARDED = frozenset({"persona", "work"})


def guarded(hits: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
    out = {}
    for path, counts in hits.items():
        if kept := {k: v for k, v in counts.items() if k not in UNGUARDED}:
            out[path] = kept
    return out


def load_baseline(root: Path = ROOT, baseline: str = BASELINE) -> dict:
    fp = root / baseline
    if not fp.is_file():
        return {"wordlist_sha256": "", "generic": {}, "personal": {}}
    return json.loads(fp.read_text(encoding="utf-8"))


def dump_baseline(data: dict) -> str:
    """一个文件一行，按路径排序：几个分支各自改小不同文件的数时，合并不冲突。"""
    lines = ["{", f'  "note": {json.dumps(data.get("note", ""), ensure_ascii=False)},',
             f'  "wordlist_sha256": {json.dumps(data.get("wordlist_sha256", ""))},']
    for i, part in enumerate(("generic", "personal")):
        rows = data.get(part, {})
        lines.append(f'  "{part}": {{')
        items = sorted(rows.items())
        for j, (path, counts) in enumerate(items):
            comma = "," if j < len(items) - 1 else ""
            lines.append(f"    {json.dumps(path, ensure_ascii=False)}: {json.dumps(dict(sorted(counts.items())))}{comma}")
        lines.append("  }" + ("," if i == 0 else ""))
    lines.append("}")
    return "\n".join(lines) + "\n"


def compare(found: dict[str, dict[str, int]], allowed: dict[str, dict[str, int]]) -> tuple[dict, dict]:
    """grown：比基线多的（文件 → {类别: (基线, 现在)}）；shrunk：比基线少的。"""
    grown: dict[str, dict[str, tuple[int, int]]] = {}
    shrunk: dict[str, dict[str, tuple[int, int]]] = {}
    found, allowed = guarded(found), guarded(allowed)
    for path in set(found) | set(allowed):
        f, a = found.get(path, {}), allowed.get(path, {})
        for cat in set(f) | set(a):
            nf, na = f.get(cat, 0), a.get(cat, 0)
            if nf > na:
                grown.setdefault(path, {})[cat] = (na, nf)
            elif nf < na:
                shrunk.setdefault(path, {})[cat] = (na, nf)
    return grown, shrunk


def shrink(found: dict[str, dict[str, int]], allowed: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
    """每一项取基线和现在的较小值，清零的去掉。永远不会把数改大。"""
    out = {}
    found, allowed = guarded(found), guarded(allowed)
    for path, counts in allowed.items():
        kept = {cat: min(n, found.get(path, {}).get(cat, 0)) for cat, n in counts.items()}
        if kept := {k: v for k, v in kept.items() if v}:
            out[path] = kept
    return out

# ---------- 命令行 ----------


def _print_report(result: dict, words: Words | None, show_files: bool, nfiles: int) -> None:
    print(f"扫了 {nfiles} 个文件。每类：几个文件 / 几处（不含原文）")
    for cat, (nf, nh) in totals(result["generic"]).items():
        print(f"  {cat:<12} {nf:>5} 个文件 {nh:>6} 处")
    if words is None:
        print(f"  （私有词表不存在：{words_path()}，个人词这部分没扫）")
    else:
        print(f"  私有词表 {words.count_words} 个词、{len(words.categories)} 类：")
        tot = totals(result["personal"])
        for cat in words.categories:
            nf, nh = tot.get(cat, (0, 0))
            print(f"  {cat:<12} {nf:>5} 个文件 {nh:>6} 处")
    if show_files:
        merged: dict[str, dict[str, int]] = defaultdict(dict)
        for part in ("generic", "personal"):
            for path, counts in result[part].items():
                merged[path].update(counts)
        for path in sorted(merged):
            print(f"{path}\t" + " ".join(f"{k}={v}" for k, v in sorted(merged[path].items())))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="数每个文件每一类个人内容的命中数，不输出原文")
    ap.add_argument("paths", nargs="*", help="要扫的文件或目录（相对仓库根）；不给就扫整个仓库跟踪的文件")
    ap.add_argument("--manifest", action="store_true", help=f"扫导出清单（{MANIFEST}）里的文件")
    ap.add_argument("--words", help=f"私有词表的位置（默认 {DEFAULT_WORDS}）")
    ap.add_argument("--files", action="store_true", help="列出每个文件每一类几处")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--check", action="store_true", help=f"和基线（{BASELINE}）比，多了少了都退出码 1")
    ap.add_argument("--shrink-baseline", action="store_true", help="把基线里已经清掉的数改小；永远不改大")
    ap.add_argument("--allow-growth", action="store_true",
                    help="和 --shrink-baseline 一起用：按现在的数重写基线（会变大）。只在往导出清单里加文件时用，提交说明写清理由")
    args = ap.parse_args(argv)

    words = load_words(Path(os.path.expanduser(args.words)) if args.words else None)
    pool = tracked_files(ROOT)
    if args.manifest:
        files = manifest_files(ROOT, files=pool)
    elif args.paths:
        files = sorted({f for f in pool for p in args.paths if _match(f, p.rstrip("/"))})
    else:
        files = pool
    result = scan(files, ROOT, words)

    if args.shrink_baseline:
        base = load_baseline()
        new = dict(base)
        new["generic"] = guarded(result["generic"]) if args.allow_growth else shrink(result["generic"], base.get("generic", {}))
        if words is not None and (args.allow_growth or base.get("wordlist_sha256") in ("", words.sha256)):
            new["personal"] = guarded(result["personal"]) if args.allow_growth else shrink(result["personal"], base.get("personal", {}))
            new["wordlist_sha256"] = words.sha256
        else:
            print("私有词表不存在或和基线记的不是同一份，个人词那部分的基线没动")
        (ROOT / BASELINE).write_text(dump_baseline(new), encoding="utf-8")
        print(f"已改写 {BASELINE}")
        return 0

    if args.json:
        print(json.dumps({"files": len(files), "wordlist": bool(words), **result,
                          "totals": {p: totals(result[p]) for p in ("generic", "personal")}}, ensure_ascii=False))
    else:
        _print_report(result, words, args.files, len(files))

    if args.check:
        base = load_baseline()
        bad = False
        parts = ["generic"] + (["personal"] if words and base.get("wordlist_sha256") == words.sha256 else [])
        for part in parts:
            grown, shrunk = compare(result[part], base.get(part, {}))
            if grown:
                bad = True
                print(f"[{part}] 比基线多了（基线 → 现在）：{grown}")
            if shrunk:
                bad = True
                print(f"[{part}] 比基线少了，跑 --manifest --shrink-baseline 改小基线：{shrunk}")
        if "personal" not in parts:
            print("个人词那部分没比：私有词表不存在，或和基线记的不是同一份")
        return 1 if bad else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
