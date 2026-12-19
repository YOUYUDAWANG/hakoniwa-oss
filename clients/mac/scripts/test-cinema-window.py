"""Run with python3 scripts/test-cinema-window.py [app executable] on macOS with ffmpeg."""
import functools
import http.server
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading


def run(app, directory):
    media = directory / "sample"
    media.mkdir()
    subprocess.run([
        "ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=navy:s=480x270:r=12",
        "-t", "30", "-an", "-c:v", "libx264", "-movflags", "+faststart", str(media / "silent.mp4"),
    ], check=True)
    (media / "index.html").write_text("""<!doctype html><meta charset="utf-8">
    <script>
    let sessionId=0;
    window.play=()=>window.webkit.messageHandlers.hkShell.postMessage({cinema:{
      id:'fixture', action:'play', sessionId:++sessionId, title:'测试影片 · 很长的片名'.repeat(6),
      url:location.origin+'/silent.mp4', start:0, seriesPrefs:{dm_on:false}
    }});
    </script>""")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(media))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        log = directory / "test.log"
        play = "probe;js:play();wait:0.8;probe;key:49;wait:0.3;probe;key:53;wait:0.6;probe"
        steps = ";".join(["delay:0.18", play, "width:885", play, "width:988", play,
                          "full", "wait:0.8", play, "full", "wait:0.7", "quit"])
        env = dict(os.environ, HAKONIWA_TEST_GALLERY=steps, HAKONIWA_TEST_LOG=str(log),
                   HAKONIWA_TEST_URL=f"http://127.0.0.1:{server.server_port}/#/space/cinema")
        try:
            subprocess.run([app], env=env, timeout=48, check=True)
        finally:
            server.shutdown()
        states = re.findall(r"probe .*?full=(\w+).*?cinema=(\w+).*?frame=(\(.*?\))", log.read_text())
        assert len(states) == 16, states
        for i in range(0, len(states), 4):
            group = states[i:i + 4]
            assert [s[1] for s in group] == ["false", "true", "true", "false"], group
            assert all(s[0] == ("true" if i == 12 else "false") for s in group), group
            assert len({s[2] for s in group}) == 1, group
            print("stable", group[0][2])


if __name__ == "__main__":
    default = Path(__file__).resolve().parents[1] / "build/Build/Products/Debug/箱庭.app/Contents/MacOS/箱庭"
    with tempfile.TemporaryDirectory(prefix="cinema-window-") as tmp:
        run(sys.argv[1] if len(sys.argv) > 1 else default, Path(tmp))
