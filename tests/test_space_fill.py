"""新空间各页占满顶栏以下的整页。

用户 2026-11-13：「这些页面都没有占整页 还是让它们都能够占整页 然后舒展开来就好了」。
浏览器里用夹具数据把台面、听歌、曲库、整页对话、五块看数和自留地各量一遍。
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPACE = ROOT / "hakoniwa" / "static" / "space"


def test_space_pages_fill_the_viewport_below_the_top_bar():
    talk = (SPACE / "space-talk.css").read_text(encoding="utf-8")
    talk_box = talk.split(".sp-talk {", 1)[1].split("}", 1)[0]
    assert "width: 100%" in talk_box and "max-width: none" in talk_box
    assert "34vw" not in talk_box and "margin: 0 auto" not in talk_box
    clear = (SPACE / "space-clear.css").read_text(encoding="utf-8")
    assert "占满顶栏以下的整页" in clear
    assert "--sp-page-pad: clamp(24px, 4vw, 56px)" in clear
    # 空台面的纯享规则仍在占满规则之前，有卡片才铺暗纱
    assert clear.index("is-pure-wallpaper) .sp-bg-vignette") < clear.index("占满顶栏以下的整页")
    music = (SPACE / "space-music.css").read_text(encoding="utf-8")
    clean = music.split('.spm-root[data-mode="clean"] {', 1)[1].split("}", 1)[0]
    assert "620px" not in clean and "height: 100%" in clean

    r = subprocess.run(
        ["node", str(Path(__file__).parent / "space_fill_viewport.mjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-4000:]
