"""Open-source repository hygiene and secret-scanning guard tests.

Ensures no hardcoded secrets/private keys and no personal paths, real-domain emails,
public IPs, or private internal references leak into the open-source repository.
"""

from __future__ import annotations

import re

from hakoniwa import privacy_scan as ps

_SECRET_LITERAL_RE = re.compile(
    r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"
    r"|\bsk-[A-Za-z0-9]{28,}\b"
    r"|\bghp_[A-Za-z0-9]{30,}\b"
    r"|\bAIza[0-9A-Za-z_-]{35}\b"
)

_SKIP_PREFIXES = ("hakoniwa/static/vendor/", "hakoniwa/static/agent-ui/")
_SECRET_SCAN_EXTS = (
    ".py", ".js", ".ts", ".tsx", ".sh", ".sql", ".json", ".yaml", ".yml",
    ".swift", ".plist", ".entitlements", ".xcconfig", ".toml",
)


def _repo_source_files() -> list[str]:
    out = []
    for rel in ps.tracked_files():
        if rel.startswith(_SKIP_PREFIXES):
            continue
        if rel in ("hakoniwa/privacy_scan.py", "tests/test_open_source_boundary.py"):
            continue
        out.append(rel)
    return out


def test_no_hardcoded_secrets_in_tracked_code():
    """Repository must never contain hardcoded private keys or production API keys."""
    hits: list[str] = []
    for rel in ps.tracked_files():
        if not rel.endswith(_SECRET_SCAN_EXTS):
            continue
        if rel.startswith("tests/"):
            continue
        fp = ps.ROOT / rel
        if not fp.is_file():
            continue
        text = fp.read_text(encoding="utf-8", errors="ignore")
        if _SECRET_LITERAL_RE.search(text):
            hits.append(rel)
    assert not hits, f"Found hardcoded secret/private-key literal in: {hits}"


def test_no_generic_privacy_leaks_in_repo():
    """Repository source files must contain zero generic privacy hits."""
    res = ps.scan(_repo_source_files(), ps.ROOT, words=None)
    assert not res["generic"], f"Generic privacy scan hits found: {res['generic']}"


def test_scanner_reports_counts_not_text(tmp_path, monkeypatch):
    """Scanner counts categories without exposing matched literal strings."""
    words = tmp_path / "words.txt"
    words.write_text("domain\tsecret-host.example\nperson\t张三丰\n", encoding="utf-8")
    monkeypatch.setenv(ps.WORDS_ENV, str(words))
    at, home, quote, num = "@", "/Us" + "ers/", "用户" + "原话", "#" + "1234"
    sample = (
        f"path = '{home}someone/x'  # {quote}「…」，见 {num}\n"
        f"mail = 'a{at}not-a-real-host-zz9.org'; ok = 'b{at}example.com'; icon = 'c{at}2x.png'\n"
        f"ip = '{'.'.join(['8'] * 4)}'; lan = '10.0.0.1'; ver = '1.2.300.4'; color = '{num}ab'\n"
        "host = 'api.secret-host.example'; who = '张三丰'\n"
    )
    (tmp_path / "f.py").write_text(sample, encoding="utf-8")
    w = ps.load_words()
    assert w is not None
    res = ps.scan(["f.py"], tmp_path, w)
    assert res["generic"]["f.py"] == {"home_path": 1, "email": 1, "public_ip": 1, "user_quote": 1, "fact_id": 1}
    assert res["personal"]["f.py"] == {"domain": 1, "person": 1}
    flat = repr(res) + repr(ps.totals(res["generic"]))
    for raw in ("someone", "not-a-real-host", "secret-host", "张三丰", "8.8."):
        assert raw not in flat


def test_baseline_only_shrinks():
    """shrink() never increases baseline counts."""
    base = {"a.py": {"email": 2, "fact_id": 1}, "b.py": {"home_path": 1}}
    found = {"a.py": {"email": 3}, "c.py": {"fact_id": 5}}
    assert ps.shrink(found, base) == {"a.py": {"email": 2}}
