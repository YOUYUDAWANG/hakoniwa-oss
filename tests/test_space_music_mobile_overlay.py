"""听歌页桌面曲库播放条与手机唱机舱/歌词队列浮层回归（2026-11-24）：
- 390x844 清爽模式进度条独立全宽、隐藏音量滑块、功能胶囊单行、唱机舱紧凑不压说话栏/浮层且零横向溢出；
- 390x844 曲库/清爽模式展开 .spm-right 时底层隐藏且禁止点击穿透，
- 840x800 半屏侧浮提高暗底遮蔽度（无毛玻璃），
- 1024x768 / 1280x800 / 1440x900 / 1920x1080 桌面曲库（含 MV 按钮）播放条三栏严守边界零重叠、进度条 >= 180px、音量条 >= 48px 可拖拽且全页无横向溢出。"""

from __future__ import annotations

import subprocess
from pathlib import Path


def test_mobile_music_overlay_hides_underlying_content():
    r = subprocess.run(
        ["node", str(Path(__file__).parent / "space_music_mobile_overlay_behavior.mjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
