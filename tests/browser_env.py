"""界面测试要的浏览器在哪：Mac 上用装着的 Chrome，服务器（OCI）上用 playwright 带的 chromium。

2026-11-13 以前这些测试只认 Mac 上的 Chrome，别处一律跳过。合并上线的检查是在 OCI 上跑的，又要求零跳过，
于是改到音乐界面的改动一条都上不了线（第 9 份 107 条全过，只因 2 条跳过被拦下）。
各个 *.mjs 脚本本来就写了「Mac 的 Chrome 不在就用 playwright 自带的」，差的只是这里的判断。"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

MAC_CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
LINUX_CHROMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")


def playwright_chromium() -> Path | None:
    found = sorted((Path.home() / ".cache" / "ms-playwright").glob("chromium-*/chrome-linux/chrome"))
    return found[-1] if found else None


def system_chrome() -> Path | None:
    for env_key in ("CHROME_PATH", "PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
        raw = (os.environ.get(env_key) or "").strip()
        if raw and Path(raw).exists():
            return Path(raw)
    if MAC_CHROME.exists():
        return MAC_CHROME
    for name in LINUX_CHROMES:
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


HAVE_BROWSER = shutil.which("node") is not None and (system_chrome() is not None or playwright_chromium() is not None)
needs_browser = pytest.mark.skipif(not HAVE_BROWSER, reason="要 node 和一个浏览器（系统 Chrome/Chromium 或 playwright 的 chromium）")
