"""Mac mini 上的换 WebM 脚本（deploy/mac/music-webm-sync.py，2026-11-16）。

起一个假的箱庭（pending / PUT）和假的「115」（按 UA 给原文件），用子进程真跑脚本：
换好的要交回去、带着钥匙和箱庭给的 UA；下短了的不交；一轮里换不成的不反复试；没钥匙、连不上返回 2。
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path

import pytest

from hakoniwa import music_remux
from test_music_remux import make_ogg_opus

SCRIPT = Path(__file__).resolve().parents[1] / "deploy" / "mac" / "music-webm-sync.py"
KEY = "hk_test_mini_key"


class FakeHakoniwa:
    def __init__(self, songs: dict[str, tuple[bytes, int]], *, exclusions=False, paged=False):
        self.songs = songs                       # 编号 → (115 上的内容, 曲库记的大小)
        self.scans = []
        self.done: dict[str, bytes] = {}
        self.calls: list[tuple[str, str, str]] = []   # (方法, 路径, 带的 UA 或钥匙)
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                u = urllib.parse.urlsplit(self.path)
                if u.path.startswith("/cdn/"):
                    sid = u.path.rsplit("/", 1)[-1]
                    fake.calls.append(("GET", u.path, self.headers.get("User-Agent", "")))
                    data = fake.songs[sid][0]
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                fake.calls.append((self.command, u.path, self.headers.get("Authorization", "")))
                if self.headers.get("Authorization") != f"Bearer {KEY}":
                    return self._json(401, {"error": "unauthorized"})
                limit = int(urllib.parse.parse_qs(u.query).get("limit", ["20"])[0])
                all_todo = [sid for sid in fake.songs if sid not in fake.done]
                todo = [sid for sid in all_todo if sid not in getattr(self, "excluded", set())]
                base = f"http://127.0.0.1:{fake.port}"
                scan = None
                if paged:
                    params = urllib.parse.parse_qs(u.query)
                    cursor = params.get("cursor", [""])[0]
                    remaining = [sid for sid in sorted(fake.songs) if sid > cursor]
                    page = remaining[:int(params.get("scan_limit", ["128"])[0])]
                    todo = [sid for sid in page if sid in todo]
                    if len(todo) > limit:
                        page = page[:page.index(todo[limit - 1]) + 1]
                    complete = len(page) == len(remaining)
                    scan = {"cursor": "" if complete else page[-1], "complete": complete,
                            "position": len(fake.songs) - len(remaining) + len(page), "total": len(fake.songs)}
                    fake.scans.append((cursor, len(page)))
                result = {"ua": "TestUA/1.0", "left": None if scan else len(all_todo),
                          "songs": [{"id": sid, "size": fake.songs[sid][1], "title": f"歌{sid}", "url": f"{base}/cdn/{sid}"} for sid in todo[:limit]]}
                if scan:
                    result["scan"] = scan
                self._json(200, result)

            def do_POST(self):
                if not exclusions:
                    return self.send_error(501)
                self.excluded = set(json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0))).get("exclude", []))
                return self.do_GET()

            def do_PUT(self):
                u = urllib.parse.urlsplit(self.path)
                fake.calls.append(("PUT", u.path, self.headers.get("Authorization", "")))
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                sid = u.path.rsplit("/", 1)[-1]
                if int(urllib.parse.parse_qs(u.query)["size"][0]) != fake.songs[sid][1]:
                    return self._json(409, {"error": "size"})
                music_remux.webm_info(body)
                fake.done[sid] = body
                self._json(200, {"ok": True})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()


def _run(home: Path, server: str, *args) -> subprocess.CompletedProcess:
    env = {"HOME": str(home), "HAKONIWA_SERVER": server, "PATH": "/usr/bin:/bin"}
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=60)


def _key(home: Path) -> None:
    (home / ".config" / "alife").mkdir(parents=True)
    (home / ".config" / "alife" / "collector.key").write_text(KEY + "\n")


@pytest.fixture
def fake():
    good = make_ogg_opus(n=300, trim=500)
    short = make_ogg_opus(n=100)
    f = FakeHakoniwa({"og1": (good, len(good)), "og2": (short, len(short) + 50)})   # og2：115 给的比曲库记的短（下载不全）
    yield f
    f.close()


def test_converts_and_hands_back(tmp_path, fake):
    _key(tmp_path)
    r = _run(tmp_path, f"http://127.0.0.1:{fake.port}")
    assert r.returncode == 1, r.stderr                                       # og2 没换成：退出码 1，下一轮再来
    assert list(fake.done) == ["og1"]
    codec, dur = music_remux.webm_info(fake.done["og1"])
    assert codec == "A_OPUS" and dur == pytest.approx((300 * 960 - 500 - 312) / 48, abs=0.01)
    assert "大小不对" in r.stderr and "换好 1 首，没换成 1 首，还剩 1 首" in r.stdout
    assert {ua for m, p, ua in fake.calls if p.startswith("/cdn/")} == {"TestUA/1.0"}            # 用箱庭给的 UA 下（115 直链和 UA 绑定）
    assert all(auth == f"Bearer {KEY}" for m, p, auth in fake.calls if not p.startswith("/cdn/"))
    assert [p for m, p, _ in fake.calls if p.startswith("/cdn/")].count("/cdn/og2") == 1          # 这一轮换不成的不反复试
    # 下一轮：只剩换不成的那首，照样试一次
    fake.songs["og2"] = (fake.songs["og2"][0], len(fake.songs["og2"][0]))
    r = _run(tmp_path, f"http://127.0.0.1:{fake.port}")
    assert r.returncode == 0 and set(fake.done) == {"og1", "og2"} and "还剩 0 首" in r.stdout
    r = _run(tmp_path, f"http://127.0.0.1:{fake.port}")
    assert r.returncode == 0 and "换好 0 首，没换成 0 首，还剩 0 首" in r.stdout                  # 没有要换的


def test_print_only_lists(tmp_path, fake):
    _key(tmp_path)
    r = _run(tmp_path, f"http://127.0.0.1:{fake.port}", "--print")
    assert r.returncode == 0 and "og1" in r.stdout and "还剩 2 首没换" in r.stdout
    assert not [p for m, p, _ in fake.calls if p.startswith("/cdn/") or m == "PUT"]          # 不下载、不交


def test_no_key_or_no_server(tmp_path, fake):
    r = _run(tmp_path, f"http://127.0.0.1:{fake.port}")
    assert r.returncode == 2 and "没有箱庭的钥匙" in r.stderr and not fake.calls
    _key(tmp_path)
    r = _run(tmp_path, "http://127.0.0.1:1")
    assert r.returncode == 2 and "连不上箱庭" in r.stderr


@pytest.fixture
def worker(monkeypatch, tmp_path):
    monkeypatch.setenv("HAKONIWA_MUSIC_SYNC_CURSOR", str(tmp_path / "scan.json"))
    spec = importlib.util.spec_from_file_location("music_webm_sync", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("name", "variant", "audio_toolbox", "fails", "encoders"), [
    ("sine-opus.opus", "apple", True, False, ["copy"]),
    ("sine-vorbis.ogg", "apple", True, False, ["aac_at"]),
    ("sine-vorbis.ogg", "apple", True, True, ["aac_at", "aac"]),
    ("sine-opus.opus", "saver", False, False, ["aac"]),
])
def test_selects_ffmpeg_audio_encoder(worker, monkeypatch, tmp_path, name, variant, audio_toolbox, fails, encoders):
    source = tmp_path / "source"
    source.write_bytes((Path(__file__).parent / "fixtures" / name).read_bytes())
    monkeypatch.setattr(worker, "find_ffmpeg", lambda: "/opt/homebrew/bin/ffmpeg")
    encoder_list = " A..... aac_at AudioToolbox" if audio_toolbox else " A..... aac Built-in AAC"
    monkeypatch.setattr(worker.subprocess, "check_output", lambda *args, **kwargs: encoder_list)
    commands = []

    def run(cmd, **kwargs):
        commands.append(cmd)
        encoder = cmd[cmd.index("-c:a") + 1]
        if fails and encoder == "aac_at":
            return subprocess.CompletedProcess(cmd, 1, "", "AudioToolbox init error")
        Path(cmd[-1]).write_bytes(b"converted")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(worker.subprocess, "run", run)
    assert worker.convert(source, variant) == b"converted"
    assert [cmd[cmd.index("-c:a") + 1] for cmd in commands] == encoders
    for cmd, encoder in zip(commands, encoders):
        assert cmd[cmd.index("-map") + 1] == "0:a:0" and "-vn" in cmd
        assert cmd[cmd.index("-movflags") + 1] == "+faststart"
        assert cmd[cmd.index("-f") + 1] == "mp4" and cmd[-1].endswith(".m4a")
        if encoder == "copy":
            assert "-b:a" not in cmd
        else:
            assert cmd[cmd.index("-b:a") + 1] == "192k"


def test_launchd_can_find_homebrew_ffmpeg(worker, monkeypatch):
    def which(name, *, path=None):
        assert name == "ffmpeg"
        return "/opt/homebrew/bin/ffmpeg" if path == "/opt/homebrew/bin:/usr/local/bin" else None

    monkeypatch.setattr(worker.shutil, "which", which)
    assert worker.find_ffmpeg() == "/opt/homebrew/bin/ffmpeg"


@pytest.mark.parametrize(("saver_all", "legacy"), [(False, False), (True, False), (False, True)])
def test_grouped_versions_share_download_and_cleanup(worker, monkeypatch, saver_all, legacy):
    monkeypatch.setattr(worker, "read_key", lambda: KEY)
    monkeypatch.setattr(worker.sys, "argv", [str(SCRIPT)] + (["--saver-all"] if saver_all else []))
    downloads, uploads = [], {}
    variants = ["webm"] if legacy else ["webm", "apple", "saver"]
    song = {"id": "song", "size": 6, "url": "https://cdn.test/song"}
    if not legacy:
        song["variants"] = variants
    pending = {"ua": "MiniTest/1.0", "left": 1, "songs": [song]}

    def urlopen(request, **kwargs):
        assert request.full_url == "https://cdn.test/song"
        assert request.get_header("User-agent") == "MiniTest/1.0"
        assert not request.has_header("Authorization")
        downloads.append(request.full_url)
        return BytesIO(b"source")

    used_paths = []
    def convert(source, variant):
        assert source.read_bytes() == b"source"
        used_paths.append(source)
        return variant.encode()

    def call(server, key, method, path, body=None, **kwargs):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
        if "/pending?" in path:
            assert method in ("GET", "POST")
            assert query["variants"] == ["webm,apple,saver"]
            assert query.get("saver_all") == (["1"] if saver_all else None)
            return {"left": 0, "songs": []} if len(uploads) == len(variants) else pending
        assert query["size"] == ["6"]
        variant = query.get("variant", ["webm"])[0]
        assert kwargs["media_type"] == ("audio/webm" if variant == "webm" else "audio/mp4")
        uploads[variant] = body
        return {"ok": True}

    monkeypatch.setattr(worker.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(worker, "convert", convert)
    monkeypatch.setattr(worker, "call", call)
    assert worker.main() == 0
    assert uploads == {variant: variant.encode() for variant in variants}
    assert len(downloads) == 1 and len(set(used_paths)) == 1 and not used_paths[0].parent.exists()


def test_raw_download_authorization_stays_on_hakoniwa(worker, monkeypatch, tmp_path):
    def urlopen(request, **kwargs):
        assert request.full_url == "https://hakoniwa.test/api/music/lyrics/align/song/audio"
        assert request.get_header("Authorization") == f"Bearer {KEY}"
        redirected = urllib.request.HTTPRedirectHandler().redirect_request(
            request, None, 302, "Found", {}, "https://cdn.test/song")
        assert redirected.get_header("User-agent") == "MiniTest/1.0"
        assert not redirected.has_header("Authorization")
        return BytesIO(b"source")

    monkeypatch.setattr(worker.urllib.request, "urlopen", urlopen)
    source = tmp_path / "source"
    worker.download({"url": "/api/music/lyrics/align/song/audio", "size": 6}, "MiniTest/1.0", source,
                    server="https://hakoniwa.test", key=KEY)
    assert source.read_bytes() == b"source"


def test_failed_first_batch_does_not_starve_later_convertible_tracks(worker, monkeypatch):
    monkeypatch.setattr(worker, 'read_key', lambda: KEY)
    monkeypatch.setattr(worker.sys, 'argv', [str(SCRIPT)])
    songs = [{'id':f'bad{i}', 'size':6, 'url':'https://cdn.test/x', 'variants':['webm']} for i in range(worker.BATCH)]
    songs.append({'id':'healthy', 'size':6, 'url':'https://cdn.test/ok', 'variants':['webm']})
    done, fetched, attempts = set(), [], []

    def call(server, key, method, path, body=None, **kwargs):
        if '/pending?' in path:
            exclude = set(json.loads(body).get('exclude', [])) if body else set()
            remaining = [song for song in songs if song['id'] not in done]
            return {'left':len(remaining), 'songs':[song for song in remaining if song['id'] not in exclude][:worker.BATCH]}
        done.add(urllib.parse.urlsplit(path).path.rsplit('/',1)[-1])
        return {'ok':True}

    def download(song, ua, target, **kwargs):
        attempts.append(song['id'])
        if song['id'].startswith('bad'):
            raise OSError('temporarily unavailable source')
        target.write_bytes(b'source')
        fetched.append(song['id'])

    monkeypatch.setattr(worker, 'call', call)
    monkeypatch.setattr(worker, 'download', download)
    monkeypatch.setattr(worker, 'convert', lambda *args: b'valid')
    assert worker.main() == 1
    assert fetched == ['healthy']
    assert done == {'healthy'}
    assert len(attempts) == worker.BATCH + 1


def test_real_worker_advances_past_a_full_failed_batch_and_retries_next_run(tmp_path):
    good = make_ogg_opus(n=300, trim=500)
    songs = {f"bad{i}": (good, len(good)+1) for i in range(20)}
    songs["healthy"] = (good, len(good))
    fake = FakeHakoniwa(songs, exclusions=True)
    try:
        _key(tmp_path)
        r = _run(tmp_path, f"http://127.0.0.1:{fake.port}")
        assert r.returncode == 1, r.stderr
        assert set(fake.done) == {"healthy"}
        assert "换好 1 首，没换成 20 首，还剩 20 首" in r.stdout
        downloads = [p for m,p,_ in fake.calls if p.startswith('/cdn/')]
        assert len(downloads) == 21 and len(set(downloads)) == 21
        assert any(m == 'POST' for m,_,_ in fake.calls)
        r = _run(tmp_path, f"http://127.0.0.1:{fake.port}")
        assert r.returncode == 1
        assert sum(p == '/cdn/bad0' for _,p,_ in fake.calls) == 2
        assert sum(p == '/cdn/healthy' for _,p,_ in fake.calls) == 1
    finally:
        fake.close()


@pytest.mark.parametrize('damage', ['truncated', 'corrupt'])
def test_real_worker_rejects_damaged_audio_then_recovers_on_next_run(tmp_path, damage):
    good = make_ogg_opus(n=300, trim=500)
    bad = bytearray(good[:-1] if damage == 'truncated' else good)
    if damage == 'corrupt':
        bad[-20] ^= 1
    # The source length agrees with the catalog: byte-count validation alone
    # must not turn a corrupt stream into a supposedly complete cached song.
    fake = FakeHakoniwa({'damaged': (bytes(bad), len(bad))}, exclusions=True)
    try:
        _key(tmp_path)
        first = _run(tmp_path, f'http://127.0.0.1:{fake.port}')
        assert first.returncode == 1, first.stderr
        assert not fake.done
        assert not any(method == 'PUT' for method, _, _ in fake.calls)
        fake.songs['damaged'] = (good, len(good))
        second = _run(tmp_path, f'http://127.0.0.1:{fake.port}')
        assert second.returncode == 0, second.stderr
        assert set(fake.done) == {'damaged'}
        assert music_remux.webm_info(fake.done['damaged'])[1] > 0
    finally:
        fake.close()


def test_worker_follows_empty_scan_pages_without_claiming_zero_backlog(worker, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv('HAKONIWA_MUSIC_SYNC_CURSOR', str(tmp_path / 'scan.json'))
    monkeypatch.setattr(worker, 'read_key', lambda: KEY)
    monkeypatch.setattr(worker.sys, 'argv', [str(SCRIPT)])
    cursors, uploads = [], []
    def call(server, key, method, path, body=None, **kwargs):
        if '/pending?' not in path:
            uploads.append(path)
            return {'ok':True}
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
        cursor = params.get('cursor', [''])[0]
        cursors.append(cursor)
        assert params.get('scan_limit') == ['128']
        if not cursor:
            return {'left':None, 'songs':[], 'scan':{'cursor':'draft-100', 'complete':False, 'position':100, 'total':101}}
        return {'left':None, 'songs':[{'id':'draft-101','size':6,'url':'https://cdn.test/source'}],
                'scan':{'cursor':'','complete':True,'position':101,'total':101}}
    monkeypatch.setattr(worker, 'call', call)
    monkeypatch.setattr(worker, 'download', lambda song, ua, target, **kw: target.write_bytes(b'source'))
    monkeypatch.setattr(worker, 'convert', lambda *args: b'valid')
    assert worker.main() == 0
    assert cursors == ['', 'draft-100'] and len(uploads) == 1
    assert '还剩 0 首' not in capsys.readouterr().out


def test_worker_resumes_scan_after_budget_and_does_not_skip_unattempted_batch(worker, monkeypatch, tmp_path):
    state = tmp_path / 'scan.json'
    monkeypatch.setenv('HAKONIWA_MUSIC_SYNC_CURSOR', str(state))
    monkeypatch.setattr(worker, 'read_key', lambda: KEY)
    monkeypatch.setattr(worker.sys, 'argv', [str(SCRIPT)])
    elapsed = [0]
    monkeypatch.setattr(worker.time, 'monotonic', lambda: elapsed[0])
    cursors, attempted = [], []
    def call(server, key, method, path, body=None, **kwargs):
        if '/pending?' not in path:
            return {'ok':True}
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
        cursor = params.get('cursor', [''])[0]
        cursors.append(cursor)
        if not cursor:
            elapsed[0] += worker.BUDGET_SECONDS
            return {'left':None, 'songs':[], 'scan':{'cursor':'draft-100','complete':False,'position':100,'total':102}}
        return {'left':None, 'songs':[{'id':sid,'size':6,'url':'https://cdn.test/source'} for sid in ('draft-101','draft-102')],
                'scan':{'cursor':'','complete':True,'position':102,'total':102}}
    def download(song, ua, target, **kwargs):
        attempted.append(song['id'])
        target.write_bytes(b'source')
        elapsed[0] += worker.BUDGET_SECONDS
    monkeypatch.setattr(worker, 'call', call)
    monkeypatch.setattr(worker, 'download', download)
    monkeypatch.setattr(worker, 'convert', lambda *args: b'valid')
    assert worker.main() == 0
    assert state.exists()
    assert worker.main() == 0
    assert cursors == ['', 'draft-100'] and attempted == ['draft-101']
    # The second item wasn't attempted before the budget elapsed: do not save
    # the page's end cursor and silently strand it until the next entire scan.
    assert json.loads(state.read_text())['cursor'] == 'draft-100'


def test_worker_print_scans_empty_pages_without_persisting_or_downloading(worker, monkeypatch, tmp_path):
    state = tmp_path / 'scan.json'
    monkeypatch.setenv('HAKONIWA_MUSIC_SYNC_CURSOR', str(state))
    monkeypatch.setattr(worker, 'read_key', lambda: KEY)
    monkeypatch.setattr(worker.sys, 'argv', [str(SCRIPT), '--print'])
    calls = []
    def pending(server, key, query, tried):
        calls.append(query)
        return {'left':None,'songs':[], 'scan':{'cursor':'draft-1' if len(calls)==1 else '',
                'complete':len(calls)>1,'position':len(calls),'total':2}}
    monkeypatch.setattr(worker, 'pending', pending)
    assert worker.main() == 0
    assert len(calls) == 2 and not state.exists()


def test_real_worker_crosses_cached_page_repairs_tail_and_retries_failure_next_scan(tmp_path):
    good = make_ogg_opus(n=300, trim=500)
    fake = FakeHakoniwa({f"draft-{i:03}": (good, len(good)) for i in range(130)}, exclusions=True, paged=True)
    fake.done.update({f"draft-{i:03}": b"already cached" for i in range(128)})
    fake.songs['draft-128'] = (good, len(good) + 1)
    try:
        _key(tmp_path)
        first = _run(tmp_path, f'http://127.0.0.1:{fake.port}')
        assert first.returncode == 1, first.stderr
        assert fake.scans == [('',128), ('draft-127',2)]
        assert 'draft-129' in fake.done and 'draft-128' not in fake.done
        fake.songs['draft-128'] = (good, len(good))
        second = _run(tmp_path, f'http://127.0.0.1:{fake.port}')
        assert second.returncode == 0, second.stderr
        assert len(fake.done) == 130
        assert sum(path == '/cdn/draft-128' for _,path,_ in fake.calls) == 2
        assert sum(path == '/cdn/draft-129' for _,path,_ in fake.calls) == 1
        assert all(size <= 128 for _,size in fake.scans)
    finally:
        fake.close()


def test_download_rejects_same_size_replacement_before_conversion(worker,monkeypatch,tmp_path):
    import hashlib
    monkeypatch.setattr(worker.urllib.request,'urlopen',lambda *a,**k:BytesIO(b'new-source'))
    song={'url':'https://cdn.test/draft','size':10,'source_version':hashlib.sha1(b'old-source').hexdigest()}
    with pytest.raises(music_remux.RemuxError,match='版本'):
        worker.download(song,'Draft',tmp_path/'source',server='https://draft.test',key=KEY)


def test_download_stops_at_advertised_size(worker,monkeypatch,tmp_path):
    class Endless(BytesIO):
        read_bytes=0
        def read(self,n=-1):
            data=super().read(n);self.read_bytes+=len(data);return data
    source=Endless(b'x'*100000)
    monkeypatch.setattr(worker.urllib.request,'urlopen',lambda *a,**k:source)
    with pytest.raises(music_remux.RemuxError):
        worker.download({'url':'https://cdn.test/draft','size':10},'Draft',tmp_path/'source',server='https://draft.test',key=KEY)
    assert source.read_bytes<=11
